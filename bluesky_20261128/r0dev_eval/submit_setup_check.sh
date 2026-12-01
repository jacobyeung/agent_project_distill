squeue -u jjyeung -h -o "%i" | sort > /dev/null; echo "== submit"; sbatch --parsable <<'JOB_EOF'
#!/usr/bin/env bash
#SBATCH -J a15_r0dev_setup
#SBATCH -A mt01
#SBATCH -p preempt
#SBATCH -q preempt_qos
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH -c 8
#SBATCH --mem=48G
#SBATCH --time=00:30:00
#SBATCH --no-requeue
#SBATCH --output=/tmp/a15_r0dev_setup_%j.out
#SBATCH --error=/tmp/a15_r0dev_setup_%j.err
# CPU-only R0-dev setup proof (lane spatial_v2_v11/r0dev_assets). No GPU requested, no model weights loaded.
# 1. Fetch + sha-verify + extract the r0dev eval code tar exactly as orchard_submit_gcs.sh's payload does.
# 2. Run the fetched launcher's own benchmark-name check and its step-1d staging block verbatim (BENCHMARKS=r0_dev):
#    stage_verified manifest + media tar (sha256 sidecars), extract media.
# 3. With the pinned e_sv Python: collect_items + preflight_media over all items (the code `cmd_run` path),
#    view selection for all items, and full HF model inputs (Qwen3.5-9B tokenizer + image processor, image_only,
#    nothink, format instruction, answer prefill = B0 protocol) for a sample; no model is loaded.
# Writes only under /tmp; uploads its log to OUT_URI. No cleanup commands (node-local /tmp is job-private).
set -euo pipefail
OUT_URI="gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201/setup_check"
GCS_CODE_TAR="gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11_r0dev.tar.zst"
QWEN_DIR="/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a"
PY="/project/community/jjyeung/45e92888780e/envs/e_sv/bin/python"
W="/tmp/orch_${SLURM_JOB_ID}"
mkdir -p "${W}/stage" "${W}/code"
LOG="${W}/setup_check.log"
exec > >(tee -a "${LOG}") 2>&1
export CLOUDSDK_CONFIG="${W}/gcloud_cfg"
mkdir -p "${CLOUDSDK_CONFIG}"
cp -r /project/community/jjyeung/gcloud/. "${CLOUDSDK_CONFIG}/"
upload_log() { sync; sleep 2; gcloud storage cp "${LOG}" "${OUT_URI}/job_${SLURM_JOB_ID}.log" >/dev/null 2>&1 || true; }
trap 'rc=$?; echo "EXIT rc=${rc} at $(date -u +%FT%TZ)"; upload_log' EXIT
echo "host=$(hostname) job=${SLURM_JOB_ID} start=$(date -u +%FT%TZ) gpus=${CUDA_VISIBLE_DEVICES:-none} nvidia_smi=$(command -v nvidia-smi >/dev/null && nvidia-smi -L 2>/dev/null | wc -l || echo 0)"

# --- 1. fetch_extract, verbatim from orchard_submit_gcs.sh's payload ---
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
echo "code tar sha256 $(awk '{print $1}' "${W}/stage/$(basename "${GCS_CODE_TAR}").sha256")"
L="${W}/code/spatial_v2/orchard_eval_qa_launch.sh"
CODE_ROOT="${W}/code"

# --- 2. the fetched launcher's own lines, executed verbatim ---
BENCHMARKS=r0_dev
STAGE_ROOT="${W}/st"
BLK="${W}/launcher_blocks.sh"
{
  sed -n '/^GCS_ROOT=/,/^GCS_R0DEV_URI=/p' "${L}"
  sed -n '/^fatal() {/p; /^log() {/p; /^has_bench() {/p' "${L}"
  sed -n '/^extract_archive() {/,/^}/p' "${L}"
  sed -n '/^stage_verified() {/,/^}/p' "${L}"
  awk '/^for b in \$\{BENCHMARKS\/\/,\/ \}; do$/ && !seen {f=1; seen=1} f {print} f && /^done$/ {exit}' "${L}"
  sed -n '/^# 1d\. Normalized benchmark JSONL/,/^LINEAGE_ARGS=()$/p' "${L}"
} > "${BLK}"
echo "== launcher lines executed ($(wc -l < "${BLK}") lines)"; cat "${BLK}"
# shellcheck disable=SC1090
source "${BLK}"
echo "BENCH_DIR=${BENCH_DIR} MEDIA_DIR=${MEDIA_DIR}"; ls -l "${BENCH_DIR}" "${ARC_DIR}"; du -sh "${MEDIA_DIR}"

# --- 3. eval code: items, media preflight, view selection, HF model inputs (no model) ---
cd "${CODE_ROOT}"
PYTHONDONTWRITEBYTECODE=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 CUDA_VISIBLE_DEVICES="" \
"${PY}" -B - "${BENCH_DIR}" "${MEDIA_DIR}" "${QWEN_DIR}" <<'PY'
import argparse, collections, hashlib, json, sys, time
bench_dir, media_dir, qwen_dir = sys.argv[1:4]
from spatial_v2 import eval_7bench_qa as E
from spatial_v2.stage3_data import select_zero_tool_eval_views
t0 = time.time()
args = argparse.Namespace(benchmarks="r0_dev", lineage_exclusions=None, data_root=bench_dir,
                          allow_count_mismatch=False, allow_missing_lineage=False)
items, meta = E.collect_items(args)          # registry count check, gold split, gold-key + tool-text asserts
print("collect_items", json.dumps(meta["counts"]))
assert len(items) == 2169
pf = E.preflight_media(items, media_dir)      # same call cmd_run makes before any model load
print("preflight_media", json.dumps(pf))
assert pf["n_items"] == 2169 and pf["kinds"] == {"r0_dev:frames": 2169}
nv = collections.Counter(); na = collections.Counter()
for it in items:                              # model-independent half of both input builders, every item
    v = select_zero_tool_eval_views(dict(it.model_input), media_root=media_dir, num_views=16, num_anchor_frames=32,
                                    timestamp_mode="anchor_norm")
    nv[len(v["sel"])] += 1; na[v["n_anchor"]] += 1
    assert v["prompt"].startswith("Frame indices (1-indexed): [")
print("views_all_items", dict(nv), "anchors", dict(na), f"{time.time()-t0:.1f}s")
assert nv == {16: 2169} and na == {32: 2169}
by_cat = collections.defaultdict(list)
for it in sorted(items, key=lambda i: hashlib.sha256(i.qid.encode()).hexdigest()):
    by_cat[it.category].append(it)
sample = [it for c in sorted(by_cat) for it in by_cat[c][:3]]
proc = E.load_hf_processor(qwen_dir, "image_only")
for prefill in (True, False):
    ad = E.HFBaselineAdapter(model=None, processor=proc, hf_info={}, device="cpu", media_root=media_dir,
                             builder_kwargs={"num_views": 16}, image_hw=(320, 320), think_mode="nothink",
                             format_instruction=True, prefill_answer=prefill)
    shapes = collections.Counter()
    for it in sample:
        b = ad.build_inputs(it.model_input)
        enc = b["enc"]
        shapes[(tuple(enc["input_ids"].shape), tuple(enc["pixel_values"].shape) if "pixel_values" in enc else None)] += 1
        assert len(b["meta"]["frame_indices"]) == 16
    print("hf_build_inputs prefill=%s n=%d shapes=%s" % (prefill, len(sample), {str(k): v for k, v in shapes.items()}))
ex = E.HFBaselineAdapter(model=None, processor=proc, hf_info={}, media_root=media_dir, builder_kwargs={"num_views": 16},
                         prefill_answer=True).build_inputs(sample[0].model_input)
print("example_generation_prefix:", repr(ex["text"][ex["text"].rfind("<|im_end|>"):]))  # no question text
print(f"R0DEV_SETUP_OK n_items={len(items)} preflight_ok={pf['n_items']} hf_inputs_built={2*len(sample)} "
      f"item_set_sha256={E.item_set_sha256(items)} elapsed_s={time.time()-t0:.0f}")
PY
JOB_EOF
sleep 20; squeue -u jjyeung -h -o "%i %j %P %q %T %M %l %R %b" | grep a15_r0dev || true
