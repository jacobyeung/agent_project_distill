#!/usr/bin/env bash
# Runs on an Orchard preempt CPU node (no GPU). Stages exactly what orchard_submit_gcs.sh + orchard_stage2_launch.sh
# stage for the E05 data path, then runs s2v12_data_probe.py (the Stage-2 loader's own functions, no model).
# Writes only node-local /tmp and gs://.../orchard_live_logs/s2_v12_lm_probe/. No deletions.
set -uo pipefail
W="/tmp/s2v12probe_${SLURM_JOB_ID}"
STAGE="${W}/stage"; DATA="${STAGE}/data"
mkdir -p "${STAGE}" "${DATA}" "${W}/code" "${W}/home" "${W}/cache/tmp" "${W}/xdgc" "${W}/mpl"
export HOME="${W}/home" CLOUDSDK_CONFIG="${W}/gcloud_cfg" TMPDIR="${W}/cache/tmp" XDG_CACHE_HOME="${W}/cache"
export HF_HOME="${W}/cache/hf" HUGGINGFACE_HUB_CACHE="${W}/cache/hf/hub" TORCH_HOME="${W}/cache/torch"
export TRITON_CACHE_DIR="${W}/cache/triton" XDG_CONFIG_HOME="${W}/xdgc" MPLCONFIGDIR="${W}/mpl"
export PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
export TOKENIZERS_PARALLELISM=false OMP_NUM_THREADS=8 MALLOC_ARENA_MAX=2
mkdir -p "${CLOUDSDK_CONFIG}"
cp -r /project/community/jjyeung/gcloud/. "${CLOUDSDK_CONFIG}/"
LOG="${W}/probe.log"
LIVE="gs://cmu-gpucloud-jjyeung/orchard_live_logs/s2_v12_lm_probe/job_${SLURM_JOB_ID}.log"
exec > >(tee -a "${LOG}") 2>&1
( while true; do sleep 30; gcloud storage cp "${LOG}" "${LIVE}" >/dev/null 2>&1; done ) &
MP=$!
trap 'kill ${MP} 2>/dev/null; sleep 1; gcloud storage cp "${LOG}" "${LIVE}" >/dev/null 2>&1' EXIT
ts() { date -u +%FT%TZ; }
echo "[$(ts)] PROBE_START host=$(hostname -s) job=${SLURM_JOB_ID} cpus=${SLURM_CPUS_PER_TASK:-?}"
df -h /tmp | tail -1

# Settings exactly as the s2_v12_lm launch resolves them.
GCS_DATA_BASE="gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1"
GCS_CODE_TAR="${GCS_DATA_BASE}/spatial_v2_code_v11.tar.zst"
CODE_SHA_EXPECT="f22c174eeef273070134e4a19a2e1eb451942ee4035eb773a24f0b0f8442d7b6"
GCS_E05_URI="${GCS_DATA_BASE}/e05_v3n_r2_s2_nodt.jsonl"
E05_SHA_EXPECT="42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792"
GCS_K1_TAR="${GCS_DATA_BASE}/k1_stage2_bundle.tar"
GCS_STAGE1B_MASK_URI="${GCS_DATA_BASE}/stage1b_mask_targets.tar.zst"
PYTHON_BIN="/project/community/jjyeung/45e92888780e/envs/e_sv/bin/python"
B0_HF_DIR="/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a"
fail() { echo "S2V12_DATA_FAIL stage=$1"; exit 1; }

# 1. Code tar: same fetch + sidecar check as orchard_submit_gcs.sh fetch_extract, plus the pinned hash.
gcloud storage cp "${GCS_CODE_TAR}" "${STAGE}/spatial_v2_code_v11.tar.zst" || fail code_cp
gcloud storage cp "${GCS_CODE_TAR}.sha256" "${STAGE}/spatial_v2_code_v11.tar.zst.sha256" || fail code_sha_cp
WANT=$(awk '{print $1}' "${STAGE}/spatial_v2_code_v11.tar.zst.sha256"); GOT=$(sha256sum "${STAGE}/spatial_v2_code_v11.tar.zst" | awk '{print $1}')
echo "[$(ts)] CODE_TAR sha256=${GOT} sidecar=${WANT} pinned=${CODE_SHA_EXPECT}"
[ "${GOT}" = "${WANT}" ] && [ "${GOT}" = "${CODE_SHA_EXPECT}" ] || fail code_sha
zstd -dc "${STAGE}/spatial_v2_code_v11.tar.zst" | tar -x -C "${W}/code" || fail code_extract
sha256sum "${W}/code/spatial_v2/orchard_stage2_launch.sh" "${W}/code/spatial_v2/stage2_data.py" "${W}/code/spatial_v2/train_stage2.py"

# 2. QA rows: the launcher's own command and local name (orchard_stage2_launch.sh lines 473-478).
E05_JSONL="${DATA}/e05_v2_all_verified.jsonl"
echo "[$(ts)] Staging E05 traces ${GCS_E05_URI} -> ${E05_JSONL}"
gcloud storage cp "${GCS_E05_URI}" "${E05_JSONL}" || fail e05_cp
E05_GOT=$(sha256sum "${E05_JSONL}" | awk '{print $1}')
echo "[$(ts)] E05 sha256=${E05_GOT} expected=${E05_SHA_EXPECT} lines=$(wc -l < "${E05_JSONL}")"
[ "${E05_GOT}" = "${E05_SHA_EXPECT}" ] || fail e05_sha

# 3. K1 bundle (launcher lines 461-466) and Stage-1B masks (lines 481-487).
echo "[$(ts)] Staging K1 dataset bundle ${GCS_K1_TAR}"
gcloud storage cp "${GCS_K1_TAR}" "${STAGE}/k1_stage2_bundle.tar" || fail k1_cp
gcloud storage cp "${GCS_K1_TAR}.sha256" "${STAGE}/k1_stage2_bundle.tar.sha256" || true
echo "[$(ts)] K1 sha256=$(sha256sum "${STAGE}/k1_stage2_bundle.tar" | awk '{print $1}') sidecar=$(awk '{print $1}' "${STAGE}/k1_stage2_bundle.tar.sha256" 2>/dev/null)"
tar -xf "${STAGE}/k1_stage2_bundle.tar" -C "${DATA}" || fail k1_extract
gcloud storage cp "${GCS_STAGE1B_MASK_URI}" "${STAGE}/stage1b_mask_targets.tar.zst" || fail mask_cp
mkdir -p "${DATA}/stage1b_mask_targets"
zstd -dc "${STAGE}/stage1b_mask_targets.tar.zst" | tar -xf - -C "${DATA}/stage1b_mask_targets" --strip-components=1 || fail mask_extract
ls "${DATA}" | head -20
echo "[$(ts)] staged; running probe"

# 4. Probe (read-only use of the pinned env and the B0 tokenizer; -B, no bytecode writes).
cd "${W}"
PYTHONPATH="${W}/code" "${PYTHON_BIN}" -B "${W}/s2v12_data_probe.py" "${DATA}" "${E05_JSONL}" "${B0_HF_DIR}" "${W}/code" 7289
RC=$?
echo "[$(ts)] PROBE_END rc=${RC}"
exit ${RC}
