# ==============================================================================
# Body of the L8 gate jobs (lane spatial_v2_v11/geom_slot_gate). submit_gate.sh prepends the #SBATCH lines and
# a header that sets KIND, LABEL, BUNDLE_URI, BUNDLE_SHA and OUT_URI, then submits the result on Orchard.
#   KIND=geom   T4(iii): fast_eval --mode native_k1 (K1-heldout) and --mode habitat_e0 (Hab90) on the cold-loaded
#               bundle, the same two calls eval_g3_gate.py's gate_geometry makes. Outputs geom_k1_heldout.json,
#               geom_hab90.json, geom_summary.json.
#   KIND=slot   T4(iv): eval_g3_gate.py --shuffle-on r0 on the fixed 1,000-item R0-dev subset (inputs/slot_subset_v1.jsonl)
#               with an empty dev_twins file (the script requires one; only R0-dev items are read). Outputs
#               g3_gate_receipt.json, preds_*.jsonl, slot_summary.json. The script's r0_dev_delta and dev_twins
#               sub-gates FAIL by construction here (no baseline, no twins), so its exit status 1 is expected.
#   KIND=setup  CPU-only proof: stages every input of geom and slot, runs imports and input construction without a
#               model (K1-heldout dataset, Hab90 npz + fast_eval --tiny on CPU, R0-dev subset items + media preflight,
#               the gate's argument parser, bundle checks, bundle-tokenizer inputs, the gate end to end with a mock
#               model), and ends with GATE_SETUP_OK.
# Writes only under node-local /tmp/gate_<job> (job-private; nothing is deleted) and to OUT_URI on GCS.
# ==============================================================================
set -euo pipefail
GCSR="gs://cmu-gpucloud-jjyeung/spatial_v2"
CODE_TAR="${GCSR}/stage2_data_v1/spatial_v2_code_s3_v11_r0dev.tar.zst"
DA3_SRC_TAR="${GCSR}/stage2_data_v1/da3_src.tar.zst"
DA3_DEPS_TAR="${GCSR}/stage2_data_v1/da3_deps.tar.zst"
K1_TAR="${GCSR}/stage2_data_v1/k1_stage2_bundle.tar"
HAB_NPZ="${GCSR}/stage3_eval_v1/geom/habitat_rand100_smoke20_rgb_gtdepth_100frames.npz"
R0_MEDIA_TAR="${GCSR}/stage3_eval_r0dev_v1/media/r0_dev_frames.tar"
INPUTS="${GCSR}/gate_v2/inputs"
PY="/project/community/jjyeung/45e92888780e/envs/e_sv/bin/python"
W="/tmp/gate_${SLURM_JOB_ID}"
mkdir -p "${W}/stage" "${W}/code" "${W}/out" "${W}/cache/tmp" "${W}/cache/xdg" "${W}/cache/hf/hub" "${W}/cache/torch" \
  "${W}/cache/triton" "${W}/cache/pip" "${W}/xdg_config" "${W}/mplconfig"
LOG="${W}/job.log"
exec > >(tee -a "${LOG}") 2>&1
export CLOUDSDK_CONFIG="${W}/gcloud_cfg"
mkdir -p "${CLOUDSDK_CONFIG}"
cp -r /project/community/jjyeung/gcloud/. "${CLOUDSDK_CONFIG}/"
export TMPDIR="${W}/cache/tmp" XDG_CACHE_HOME="${W}/cache/xdg" HF_HOME="${W}/cache/hf" HUGGINGFACE_HUB_CACHE="${W}/cache/hf/hub" \
  TORCH_HOME="${W}/cache/torch" TRITON_CACHE_DIR="${W}/cache/triton" PIP_CACHE_DIR="${W}/cache/pip" \
  XDG_CONFIG_HOME="${W}/xdg_config" MPLCONFIGDIR="${W}/mplconfig" \
  HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
  PYTHONFAULTHANDLER=1 MALLOC_ARENA_MAX=2 OMP_NUM_THREADS=8 PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True"
upload_log() { sync; gcloud storage cp "${LOG}" "${OUT_URI%/}/job_${SLURM_JOB_ID}.log" >/dev/null 2>&1 || true; }
( while true; do sleep 60; upload_log; done ) >/dev/null 2>&1 &
MIRROR_PID=$!
trap 'rc=$?; echo "EXIT rc=${rc} kind=${KIND} label=${LABEL} at $(date -u +%FT%TZ)"; kill "${MIRROR_PID}" 2>/dev/null || true; sleep 2; upload_log' EXIT
T0=$(date +%s)
el() { echo "$(( $(date +%s) - T0 ))s"; }
echo "host=$(hostname) job=${SLURM_JOB_ID} kind=${KIND} label=${LABEL} start=$(date -u +%FT%TZ) gpus=${CUDA_VISIBLE_DEVICES:-none} nvidia_smi=$( (nvidia-smi -L 2>/dev/null || true) | wc -l)"
echo "bundle=${BUNDLE_URI:-none} sha=${BUNDLE_SHA:-none} out=${OUT_URI}"
df -h /tmp | tail -1

# Copy one GCS object and its .sha256 sidecar; compare the sidecar's first field with the file's sha256 (fail closed).
stage_verified() {
  local uri="$1" dir="$2" name want got
  name="$(basename "${uri}")"
  gcloud storage cp "${uri}" "${dir}/${name}" >/dev/null
  gcloud storage cp "${uri}.sha256" "${dir}/${name}.sha256" >/dev/null
  want="$(awk '{print $1}' "${dir}/${name}.sha256")"
  got="$(sha256sum "${dir}/${name}" | awk '{print $1}')"
  [ "${want}" = "${got}" ] || { echo "FATAL: sha256 mismatch for ${uri}: want ${want} got ${got}" >&2; exit 1; }
  echo "[stage] ${name} sha256 OK ${got} ($(el))"
}

# --- code (r0dev eval tar: eval_g3_gate.py and fast_eval.py identical to the repository's) + DA3 source/deps ---
stage_verified "${CODE_TAR}" "${W}/stage"
zstd -dc "${W}/stage/$(basename "${CODE_TAR}")" | tar -x -C "${W}/code"
CODE_ROOT="${W}/code"
[ -f "${CODE_ROOT}/spatial_v2/eval_g3_gate.py" ] && [ -f "${CODE_ROOT}/spatial_v2/fast_eval.py" ] || { echo "FATAL: code tar lacks gate scripts" >&2; exit 1; }
sha256sum "${CODE_ROOT}/spatial_v2/eval_g3_gate.py" "${CODE_ROOT}/spatial_v2/fast_eval.py" "${CODE_ROOT}/spatial_v2/eval_7bench_qa.py"
for t in "${DA3_SRC_TAR}" "${DA3_DEPS_TAR}"; do
  stage_verified "${t}" "${W}/stage"
  d="${W}/$(basename "${t}" .tar.zst)"; mkdir -p "${d}"
  zstd -dc "${W}/stage/$(basename "${t}")" | tar -x -C "${d}"
done
FOUND_DA3="$(find "${W}/da3_src" -maxdepth 4 -type d -name depth_anything_3 | head -n 1 || true)"
FOUND_ADDICT="$(find "${W}/da3_deps" -maxdepth 3 -type d -name addict | head -n 1 || true)"
[ -n "${FOUND_DA3}" ] && [ -n "${FOUND_ADDICT}" ] || { echo "FATAL: depth_anything_3 / addict not found in DA3 tars" >&2; exit 1; }
DA3_SRC_DIR="$(dirname "${FOUND_DA3}")"; DA3_DEPS_DIR="$(dirname "${FOUND_ADDICT}")"
export PYTHONPATH="${CODE_ROOT}:${DA3_SRC_DIR}:${DA3_DEPS_DIR}:${W}/mock"
echo "PYTHONPATH=${PYTHONPATH}"
cd "${CODE_ROOT}"
"${PY}" -B -c '
import torch, transformers, addict, depth_anything_3
import spatial_v2.fast_eval, spatial_v2.eval_g3_gate, spatial_v2.stage3_data
from spatial_v2.train_stage2 import cold_load_consolidated_bundle
from spatial_v2.stage2_model import SpatialV2Stage2Model
assert hasattr(SpatialV2Stage2Model, "generate_zero_tool")
print(f"[preflight] imports OK torch={torch.__version__} transformers={transformers.__version__} cuda={torch.cuda.is_available()}")
'

stage_bundle() {
  BUNDLE_DIR="${W}/bundle"; mkdir -p "${BUNDLE_DIR}"
  gcloud storage cp -r "${BUNDLE_URI%/}/*" "${BUNDLE_DIR}/" >/dev/null
  local got; got="$(sha256sum "${BUNDLE_DIR}/model_consolidated.safetensors" | awk '{print $1}')"
  [ "${got}" = "${BUNDLE_SHA}" ] || { echo "FATAL: bundle sha256 ${got} != expected ${BUNDLE_SHA}" >&2; exit 1; }
  echo "[stage] bundle sha256 OK ${got} ($(el)); files: $(ls "${BUNDLE_DIR}" | tr '\n' ' ')"
}
stage_k1() {
  stage_verified "${K1_TAR}" "${W}/stage"
  K1="${W}/k1"; mkdir -p "${K1}"
  tar -xf "${W}/stage/$(basename "${K1_TAR}")" -C "${K1}"
  echo "[stage] K1 extracted ($(el)): $(ls "${K1}" | tr '\n' ' ')"
  GEOM_PATH_ARGS=(--manifest "${K1}/manifest_train_clean.json" --frames-root "${K1}/frames" --gt-root "${K1}/gt"
                  --excl-dir "${K1}/exclusions" --habitat-npz "${W}/stage/$(basename "${HAB_NPZ}")")
}
stage_r0() {
  stage_verified "${R0_MEDIA_TAR}" "${W}/stage"
  MEDIA_DIR="${W}/media"; mkdir -p "${MEDIA_DIR}"
  tar -xf "${W}/stage/$(basename "${R0_MEDIA_TAR}")" -C "${MEDIA_DIR}"
  stage_verified "${INPUTS}/slot_subset_v1.jsonl" "${W}/stage"
  stage_verified "${INPUTS}/dev_twins_empty.jsonl" "${W}/stage"
  SUBSET="${W}/stage/slot_subset_v1.jsonl"; TWINS_EMPTY="${W}/stage/dev_twins_empty.jsonl"
}
# eval_g3_gate.py argument list for T4(iv), shared by KIND=slot and the KIND=setup mock run.
slot_gate_args() {
  SLOT_ARGS=(gate --bundle-dir "${BUNDLE_DIR}" --expected-bundle-sha256 "${BUNDLE_SHA}"
    --r0-dev-jsonl "${SUBSET}" --dev-twins-jsonl "${TWINS_EMPTY}" --out-dir "$1"
    --shuffle-on r0 --shuffle-seed 0 --media-root "${MEDIA_DIR}"
    --input-builder spatial_v2.stage3_data:build_zero_tool_eval_inputs --num-views 16 --max-new-tokens 32 --dtype bf16
    --latency-max-p95-ms 1000000000 --log-every 50)
}

case "${KIND}" in
geom)
  stage_verified "${HAB_NPZ}" "${W}/stage"
  stage_k1
  stage_bundle
  nvidia-smi --query-gpu=name,memory.total,memory.used --format=csv,noheader
  for spec in "native_k1:k1_heldout" "habitat_e0:hab90"; do
    mode="${spec%%:*}"; name="${spec##*:}"
    echo "[geom] fast_eval --mode ${mode} start ($(el))"
    "${PY}" -B -m spatial_v2.fast_eval --mode "${mode}" --bundle-dir "${BUNDLE_DIR}" --out-json "${W}/out/geom_${name}.json" \
      "${GEOM_PATH_ARGS[@]}" > "${W}/out/fast_eval_${name}.stdout" 2> "${W}/out/fast_eval_${name}.stderr" \
      || { echo "FATAL: fast_eval ${mode} failed"; tail -n 60 "${W}/out/fast_eval_${name}.stderr"; exit 1; }
    tail -n 5 "${W}/out/fast_eval_${name}.stderr" || true
    echo "[geom] fast_eval --mode ${mode} done ($(el))"
  done
  "${PY}" -B - "${W}/out" "${BUNDLE_SHA}" "${LABEL}" "${SLURM_JOB_ID}" <<'PY'
import json, sys
from pathlib import Path
out, sha, label, job = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
k1 = json.loads((out / "geom_k1_heldout.json").read_text())["native_k1_heldout"]
hab = json.loads((out / "geom_hab90.json").read_text())["habitat_e0"]
cur = {  # the same keys and sources as eval_g3_gate.gate_geometry's `cur`
    "k1_rot_med_deg": k1.get("overall", {}).get("rot_med_deg"),
    "k1_absrel": k1.get("overall", {}).get("absrel"),
    "k1_delta1": k1.get("overall", {}).get("delta1"),
    "hab90_fovfix_absrel": hab.get("fovfix", {}).get("absrel"),
    "hab90_fovfix_delta1": hab.get("fovfix", {}).get("delta1"),
    "latency_p95_ms": k1.get("latency_batch1_ms", {}).get("p95"),
}
summ = {"kind": "gate_v2_geom_summary", "label": label, "job": job, "bundle_sha256": sha, "current": cur,
        "k1_num_clips": k1.get("num_clips"), "k1_heads_trained": k1.get("heads_trained"),
        "k1_trained_subsystems": k1.get("trained_subsystems"), "k1_elapsed_sec": k1.get("elapsed_sec"),
        "k1_overall": k1.get("overall"), "hab90_num_episodes": hab.get("num_episodes"), "hab90_num_frames": hab.get("num_frames"),
        "hab90_heads_trained": hab.get("heads_trained"), "hab90_raw": hab.get("raw"), "hab90_fovfix": hab.get("fovfix"),
        "hab90_latency_batch1_ms": hab.get("latency_batch1_ms"), "k1_peak_vram_gib": k1.get("peak_vram_gib")}
(out / "geom_summary.json").write_text(json.dumps(summ, indent=2) + "\n")
print(json.dumps(summ, indent=2))
assert k1.get("num_clips") and hab.get("num_frames"), "empty geometry evaluation"
PY
  for f in geom_k1_heldout.json geom_hab90.json geom_summary.json fast_eval_k1_heldout.stderr fast_eval_hab90.stderr; do
    gcloud storage cp "${W}/out/${f}" "${OUT_URI%/}/${f}" >/dev/null
  done
  gcloud storage ls "${OUT_URI%/}/geom_summary.json" >/dev/null
  echo "GEOM_DONE label=${LABEL} ($(el))"
  ;;
slot)
  stage_r0
  stage_bundle
  nvidia-smi --query-gpu=name,memory.total,memory.used --format=csv,noheader
  slot_gate_args "${W}/out"
  echo "[slot] eval_g3_gate start ($(el)): ${SLOT_ARGS[*]}"
  set +e
  "${PY}" -B -m spatial_v2.eval_g3_gate "${SLOT_ARGS[@]}"
  rc=$?
  set -e
  echo "[slot] eval_g3_gate exit ${rc} ($(el)); 1 is expected (r0_dev_delta and dev_twins FAIL by construction)"
  [ "${rc}" -le 1 ] && [ -f "${W}/out/g3_gate_receipt.json" ] || { echo "FATAL: eval_g3_gate failed (rc=${rc})"; exit 1; }
  "${PY}" -B - "${W}/out" "${LABEL}" "${SLURM_JOB_ID}" <<'PY'
import json, sys
from pathlib import Path
out, label, job = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
rec = json.loads((out / "g3_gate_receipt.json").read_text())
s = rec["gates"]["slot_shuffle_drop"]
summ = {"kind": "gate_v2_slot_summary", "label": label, "job": job, "bundle_sha256": rec["bundle_sha256"],
        "slot_shuffle_drop": s, "inputs": rec["inputs"], "thresholds": rec["thresholds"], "qa_latency_ms": rec["qa_latency_ms"],
        "elapsed_sec": rec["elapsed_sec"], "model_source": rec["model_source"]}
(out / "slot_summary.json").write_text(json.dumps(summ, indent=2) + "\n")
print(json.dumps(summ, indent=2))
assert s.get("n") == 1000 and rec["model_source"] == "bundle", s
PY
  for f in g3_gate_receipt.json slot_summary.json preds_r0_dev_none.jsonl preds_shuffle.jsonl preds_dev_twins_none.jsonl; do
    gcloud storage cp "${W}/out/${f}" "${OUT_URI%/}/${f}" >/dev/null
  done
  gcloud storage ls "${OUT_URI%/}/slot_summary.json" >/dev/null
  echo "SLOT_DONE label=${LABEL} ($(el))"
  ;;
setup)
  export CUDA_VISIBLE_DEVICES=""
  stage_verified "${HAB_NPZ}" "${W}/stage"
  stage_k1
  stage_r0
  # 1. Geometry inputs: the K1-heldout split exactly as fast_eval builds it, every clip loaded and collated; Hab90 npz
  #    read as fast_eval reads it; fast_eval's own CLI (--mode habitat_e0 --tiny) end to end on CPU with the real npz.
  "${PY}" -B - "${K1}" "${W}/stage/$(basename "${HAB_NPZ}")" <<'PY'
import sys, time, numpy as np
from torch.utils.data import DataLoader
from spatial_v2.data_k1_local import LocalK1CaptureDataset, collate_k1_batch
k1, hab = sys.argv[1], sys.argv[2]
t0 = time.time()
ds = LocalK1CaptureDataset(split="val", num_views=16, grid_h=20, grid_w=20, manifest_path=f"{k1}/manifest_train_clean.json",
                           frames_root=f"{k1}/frames", excl_dir=f"{k1}/exclusions", gt_root=f"{k1}/gt", random_subsample=False)
print("K1-heldout (split=val) captures:", len(ds), "rooms:", len({r.room for r in ds.records}), "summary keys:", sorted(ds.split_summary)[:12])
n = 0
for b in DataLoader(ds, batch_size=1, shuffle=False, num_workers=2, collate_fn=collate_k1_batch):
    n += 1
    if n == 1:
        print("batch keys:", sorted(b)[:20], "rgb_da3", tuple(b["rgb_da3"].shape), "depth_gt", tuple(b["depth_gt"].shape))
print(f"K1-heldout clips loaded: {n} in {time.time() - t0:.0f}s")
z = np.load(hab, allow_pickle=True)
ep = z["episode_ids"] if "episode_ids" in z.files else np.arange(len(z["rgb"])) // 5
print("Hab90 npz:", {k: tuple(z[k].shape) for k in z.files}, "episodes:", len(set(ep.tolist())))
assert n == len(ds) and n > 0
PY
  "${PY}" -B -m spatial_v2.fast_eval --mode habitat_e0 --tiny --out-json "${W}/out/setup_hab90_tiny.json" "${GEOM_PATH_ARGS[@]}" > "${W}/out/setup_hab90_tiny.stdout"
  "${PY}" -B -c 'import json,sys; h=json.load(open(sys.argv[1]))["habitat_e0"]; print("fast_eval --tiny habitat_e0 on CPU:", h["num_episodes"], "episodes", h["num_frames"], "frames, fovfix", h["fovfix"], "weights", h["weights_source"])' "${W}/out/setup_hab90_tiny.json"
  echo "[setup] geometry inputs OK ($(el))"
  # 2. Slot inputs: the gate's own loaders and media preflight on the 1,000-item subset.
  "${PY}" -B - "${SUBSET}" "${TWINS_EMPTY}" "${MEDIA_DIR}" <<'PY'
import sys, collections
from spatial_v2 import eval_7bench_qa as E
r0 = E.load_items(sys.argv[1], benchmark="r0_dev"); tw = E.load_items(sys.argv[2], benchmark="dev_twins")
print("subset items:", len(r0), dict(sorted(collections.Counter(i.category for i in r0).items())), "dev_twins items:", len(tw))
print("preflight_media:", E.preflight_media(r0 + tw, sys.argv[3]))
assert len(r0) == 1000 and not tw
PY
  # 3. Bundle checks (Stage-2 parent: the bundle without manifest.json) and bundle-tokenizer inputs for 24 subset items.
  stage_bundle
  "${PY}" -B - "${BUNDLE_DIR}" "${BUNDLE_SHA}" "${SUBSET}" "${MEDIA_DIR}" <<'PY'
import sys, time
from spatial_v2 import eval_7bench_qa as E
from spatial_v2.stage3_data import build_zero_tool_eval_inputs
bdir, sha, sub, media = sys.argv[1:5]
t0 = time.time()
info = E.verify_sealed_bundle(bdir, sha, 72)
print("verify_sealed_bundle:", {k: info[k] for k in ("bundle_sha256", "num_tensors", "gated_deltanet_fp32", "stage")}, f"{time.time()-t0:.0f}s")
tok = E.load_eval_tokenizer(bdir)
items = E.load_items(sub, benchmark="r0_dev")
for it in items[:24]:
    kw = build_zero_tool_eval_inputs(dict(it.model_input), tokenizer=tok, model=None, device="cpu", media_root=media, num_views=16)
print("bundle-tokenizer inputs built for 24 items; rgb_qwen", tuple(kw["rgb_qwen"].shape), "input_ids", tuple(kw["input_ids"].shape))
PY
  # 4. The slot gate end to end with a mock model (same argument list as KIND=slot plus --mock-model; no weights loaded).
  mkdir -p "${W}/mock"
  cat > "${W}/mock/gate_v2_mock.py" <<'MOCK'
"""Mock generate_zero_tool model for the CPU setup proof: a fixed, item-independent answer (never reads gold)."""
class _M:
    is_mock = True
    training = False
    def generate_zero_tool(self, prompt_text, model_input, max_new_tokens=32, temperature=0.0, slot_intervention_mode="none", **_):
        text = "<answer>A</answer>" if model_input.get("options") else "<answer>2</answer>"
        return {"generated_ids": None, "texts": [text], "prefill_ms": 1.0, "decode_ms": 1.0}
def make(bundle_dir=None):
    return _M()
MOCK
  slot_gate_args "${W}/out/mock_gate"
  MOCK_ARGS=(); skip=0
  for a in "${SLOT_ARGS[@]}"; do  # the mock adapter has no tokenizer: drop --input-builder (default text builder)
    if [ "${skip}" = 1 ]; then skip=0; continue; fi
    if [ "${a}" = "--input-builder" ]; then skip=1; continue; fi
    MOCK_ARGS+=("${a}")
  done
  set +e
  "${PY}" -B -m spatial_v2.eval_g3_gate "${MOCK_ARGS[@]}" --mock-model gate_v2_mock:make
  rc=$?
  set -e
  echo "[setup] mock eval_g3_gate exit ${rc} (1 expected)"
  "${PY}" -B -c 'import json,sys; r=json.load(open(sys.argv[1])); s=r["gates"]["slot_shuffle_drop"]; print("mock receipt: model_source", r["model_source"], "slot n", s["n"], "drop_pp", s["drop_pp"], "verdicts", {k: v["verdict"] for k, v in r["gates"].items()}); assert s["n"] == 1000 and r["model_source"] == "mock"' "${W}/out/mock_gate/g3_gate_receipt.json"
  gcloud storage cp "${W}/out/mock_gate/g3_gate_receipt.json" "${OUT_URI%/}/mock_g3_gate_receipt.json" >/dev/null
  echo "GATE_SETUP_OK job=${SLURM_JOB_ID} k1_heldout_and_hab90_inputs=ok slot_subset=1000 bundle_checks=ok mock_gate=ok elapsed=$(el)"
  ;;
*) echo "FATAL: unknown KIND=${KIND}" >&2; exit 2 ;;
esac
