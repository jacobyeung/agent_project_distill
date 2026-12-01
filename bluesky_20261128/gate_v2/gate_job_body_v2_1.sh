# ==============================================================================
# Body of the gate jobs, v2.1 (reports/design_s3_redo_v2_1_gate_addendum.md, amendment A1). submit_gate_v2_1.sh
# prepends the #SBATCH lines and a header that sets KIND, LABEL, BUNDLE_URI, BUNDLE_SHA and OUT_URI.
# Identical to gate_job_body.sh except in KIND=geom:
#   - the Hab90 pass runs through a recording wrapper (fast_eval_perunit.py, written below) that calls fast_eval's own
#     main() with the same arguments and saves the per-episode depth rows fast_eval computes but does not write
#     (geom_hab90_per_episode.json). The evaluation code is not changed. The wrapper checks that the recorded rows
#     reproduce the receipt's raw and fovfix means exactly (nanmean, 5 decimals) and exits 1 otherwise.
#   - K1-heldout is unchanged (fast_eval already saves per_clip in geom_k1_heldout.json).
#   - geom_summary.json gains k1_per_clip_n, hab90_per_episode_n and hab90_per_episode_reproduced; outputs go to
#     OUT_URI (.../<label>/geom_v2_1/), never over the v2 outputs in .../<label>/geom/.
# KIND=slot is unchanged from gate_job_body.sh (outputs .../<label>/slot/). KIND=setup is not carried over (use gate_job_body.sh).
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
mkdir -p "${W}/stage" "${W}/code" "${W}/out" "${W}/wrap" "${W}/cache/tmp" "${W}/cache/xdg" "${W}/cache/hf/hub" "${W}/cache/torch" \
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
echo "host=$(hostname) job=${SLURM_JOB_ID} kind=${KIND} label=${LABEL} body=gate_job_body_v2_1 start=$(date -u +%FT%TZ) gpus=${CUDA_VISIBLE_DEVICES:-none} nvidia_smi=$( (nvidia-smi -L 2>/dev/null || true) | wc -l)"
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
assert callable(spatial_v2.fast_eval._compute_depth_metrics_np)
print(f"[preflight] imports OK torch={torch.__version__} transformers={transformers.__version__} cuda={torch.cuda.is_available()}")
'

# --- v2.1 recording wrapper for the Hab90 pass (written here so the job script stays one file) ---
cat > "${W}/wrap/fast_eval_perunit.py" <<'PYWRAP'
"""Gate v2.1 wrapper: run spatial_v2.fast_eval's own main() unchanged and save the per-episode Habitat depth rows.

Usage: python -B fast_eval_perunit.py <per_episode_out.json> <fast_eval arguments ...>   (--mode habitat_e0 only)
eval_habitat_e0_fov computes one _compute_depth_metrics_np row per episode for `raw` and then for `fovfix`, and saves
only their nanmean rounded to 5 decimals. This wrapper records every call while main() runs, then requires that
(a) there are exactly 2 x num_episodes calls, alternating raw, fovfix in episode order, and (b) the nanmean of the
recorded rows, rounded to 5 decimals as fast_eval rounds it, equals every reported raw and fovfix metric. Exit 1 otherwise.
"""
import json
import sys

import numpy as np

import spatial_v2.fast_eval as FE

KEYS = ("absrel", "si_absrel", "delta1", "delta2", "median_scale_ratio")


def main():
    out_path, args = sys.argv[1], sys.argv[2:]
    rec = []
    orig = FE._compute_depth_metrics_np

    def recording(pred, gt, valid):
        r = orig(pred, gt, valid)
        rec.append(dict(r))
        return r

    FE._compute_depth_metrics_np = recording
    sys.argv = ["spatial_v2.fast_eval"] + args
    try:
        FE.main()
    finally:
        FE._compute_depth_metrics_np = orig
    a = FE.parse_args()
    if a.mode != "habitat_e0":
        raise SystemExit("fast_eval_perunit.py is for --mode habitat_e0 only")
    hab = json.loads(open(a.out_json).read())["habitat_e0"]
    npz = np.load(str(a.habitat_npz), allow_pickle=True)
    n_frames = len(npz["rgb"])
    ep_ids = npz["episode_ids"] if "episode_ids" in npz.files else (np.arange(n_frames) // 5)
    ep_to_idx = {}
    for i, ep in enumerate(ep_ids.tolist()):  # the grouping eval_habitat_e0_fov applies
        ep_to_idx.setdefault(int(ep), []).append(i)
    episodes = sorted(ep_to_idx.items())
    if a.max_episodes is not None:
        episodes = episodes[: a.max_episodes]
    problems = []
    if len(rec) != 2 * len(episodes) or hab.get("num_episodes") != len(episodes):
        problems.append(f"recorded {len(rec)} rows for {len(episodes)} episodes (receipt num_episodes {hab.get('num_episodes')})")
    raw_rows, fov_rows = rec[0::2], rec[1::2]
    check = {}
    if not problems:
        for name, rows in (("raw", raw_rows), ("fovfix", fov_rows)):
            for k in KEYS:
                got = round(float(np.nanmean([r[k] for r in rows])), 5)
                check[f"{name}.{k}"] = [got, hab[name][k]]
                if got != hab[name][k]:
                    problems.append(f"{name}.{k}: recorded mean {got} != receipt {hab[name][k]}")
    out = {"kind": "gate_v2_1_hab90_per_episode", "unit": "episode", "num_episodes": len(episodes),
           "num_frames": sum(len(ix) for _, ix in episodes), "receipt_reproduced": not problems, "problems": problems,
           "check": check,
           "episodes": [{"episode_id": int(e), "frame_indices": [int(i) for i in ix], "raw": raw_rows[j] if j < len(raw_rows) else None,
                         "fovfix": fov_rows[j] if j < len(fov_rows) else None} for j, (e, ix) in enumerate(episodes)]}
    with open(out_path, "w") as f:
        f.write(json.dumps(out, indent=2) + "\n")
    print(f"[perunit] episodes {len(episodes)} rows {len(rec)} receipt_reproduced {not problems} {problems}", flush=True)
    if problems:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
PYWRAP
sha256sum "${W}/wrap/fast_eval_perunit.py"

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
  echo "[geom] fast_eval --mode native_k1 start ($(el))"
  "${PY}" -B -m spatial_v2.fast_eval --mode native_k1 --bundle-dir "${BUNDLE_DIR}" --out-json "${W}/out/geom_k1_heldout.json" \
    "${GEOM_PATH_ARGS[@]}" > "${W}/out/fast_eval_k1_heldout.stdout" 2> "${W}/out/fast_eval_k1_heldout.stderr" \
    || { echo "FATAL: fast_eval native_k1 failed"; tail -n 60 "${W}/out/fast_eval_k1_heldout.stderr"; exit 1; }
  tail -n 5 "${W}/out/fast_eval_k1_heldout.stderr" || true
  echo "[geom] fast_eval --mode native_k1 done ($(el))"
  echo "[geom] fast_eval --mode habitat_e0 (recording wrapper) start ($(el))"
  "${PY}" -B "${W}/wrap/fast_eval_perunit.py" "${W}/out/geom_hab90_per_episode.json" --mode habitat_e0 --bundle-dir "${BUNDLE_DIR}" \
    --out-json "${W}/out/geom_hab90.json" "${GEOM_PATH_ARGS[@]}" > "${W}/out/fast_eval_hab90.stdout" 2> "${W}/out/fast_eval_hab90.stderr" \
    || { echo "FATAL: fast_eval habitat_e0 (recording wrapper) failed"; tail -n 60 "${W}/out/fast_eval_hab90.stderr"; tail -n 5 "${W}/out/fast_eval_hab90.stdout";
         for f in geom_k1_heldout.json geom_hab90.json geom_hab90_per_episode.json fast_eval_k1_heldout.stderr fast_eval_hab90.stderr fast_eval_hab90.stdout; do
           [ -f "${W}/out/${f}" ] && gcloud storage cp "${W}/out/${f}" "${OUT_URI%/}/diagnostic_${f}" >/dev/null 2>&1 || true
         done
         echo "uploaded what exists as diagnostic_* (no geom_summary.json: the attempt counts as missing, addendum A3.2)"; exit 1; }
  tail -n 5 "${W}/out/fast_eval_hab90.stderr" || true
  grep '^\[perunit\]' "${W}/out/fast_eval_hab90.stdout" || true
  echo "[geom] fast_eval --mode habitat_e0 done ($(el))"
  "${PY}" -B - "${W}/out" "${BUNDLE_SHA}" "${LABEL}" "${SLURM_JOB_ID}" <<'PY'
import json, sys
from pathlib import Path
out, sha, label, job = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
k1 = json.loads((out / "geom_k1_heldout.json").read_text())["native_k1_heldout"]
hab = json.loads((out / "geom_hab90.json").read_text())["habitat_e0"]
pe = json.loads((out / "geom_hab90_per_episode.json").read_text())
cur = {  # the same keys and sources as eval_g3_gate.gate_geometry's `cur`
    "k1_rot_med_deg": k1.get("overall", {}).get("rot_med_deg"),
    "k1_absrel": k1.get("overall", {}).get("absrel"),
    "k1_delta1": k1.get("overall", {}).get("delta1"),
    "hab90_fovfix_absrel": hab.get("fovfix", {}).get("absrel"),
    "hab90_fovfix_delta1": hab.get("fovfix", {}).get("delta1"),
    "latency_p95_ms": k1.get("latency_batch1_ms", {}).get("p95"),
}
summ = {"kind": "gate_v2_geom_summary", "body": "gate_job_body_v2_1", "label": label, "job": job, "bundle_sha256": sha, "current": cur,
        "k1_num_clips": k1.get("num_clips"), "k1_heads_trained": k1.get("heads_trained"),
        "k1_trained_subsystems": k1.get("trained_subsystems"), "k1_elapsed_sec": k1.get("elapsed_sec"),
        "k1_overall": k1.get("overall"), "hab90_num_episodes": hab.get("num_episodes"), "hab90_num_frames": hab.get("num_frames"),
        "hab90_heads_trained": hab.get("heads_trained"), "hab90_raw": hab.get("raw"), "hab90_fovfix": hab.get("fovfix"),
        "hab90_latency_batch1_ms": hab.get("latency_batch1_ms"), "k1_peak_vram_gib": k1.get("peak_vram_gib"),
        "k1_per_clip_n": len(k1.get("per_clip") or []), "hab90_per_episode_n": len(pe.get("episodes") or []),
        "hab90_per_episode_reproduced": pe.get("receipt_reproduced")}
(out / "geom_summary.json").write_text(json.dumps(summ, indent=2) + "\n")
print(json.dumps(summ, indent=2))
assert k1.get("num_clips") and hab.get("num_frames"), "empty geometry evaluation"
assert summ["k1_per_clip_n"] == k1.get("num_clips") and summ["hab90_per_episode_n"] == hab.get("num_episodes") and pe.get("receipt_reproduced") is True, "per-unit values incomplete"
PY
  for f in geom_k1_heldout.json geom_hab90.json geom_hab90_per_episode.json geom_summary.json fast_eval_k1_heldout.stderr fast_eval_hab90.stderr; do
    gcloud storage cp "${W}/out/${f}" "${OUT_URI%/}/${f}" >/dev/null
  done
  gcloud storage ls "${OUT_URI%/}/geom_summary.json" >/dev/null
  echo "GEOM_DONE label=${LABEL} body=v2_1 ($(el))"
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
*) echo "FATAL: KIND=${KIND} is not geom or slot in gate_job_body_v2_1 (setup: use gate_job_body.sh)" >&2; exit 2 ;;
esac
