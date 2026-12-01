#!/usr/bin/env bash
# B1' job body (Orchard compute node). Started by submit_b1prime.sh's bootstrap after it fetched and sha256-verified
# both code tars into ${W}/code (spatial_v2_code_s3_v11.tar.zst 159e269e... and the b1prime code tar).
#   B1P_JOB=proof : CPU-only proofs (data path over all rows, every training example, B0 tensor names, tiny-model trainer)
#   B1P_JOB=smoke : one GPU: compute timing at full LM scope + a short FSDP2 smoke run + export + reload/answer
#   B1P_JOB=full  : four GPUs: both phases, export, reload/answer
# Writes only node-local ${W} (= /tmp/b1p_<job>) and the run's new GCS prefixes. No deletions. Zero /project or /home writes.
set -uo pipefail
W="${W:?}"
JOB="${B1P_JOB:?}"
RUN_ID="${RUN_ID:?}"
GCS_OUT_URI="${GCS_OUT_URI:?}"
GCS_LIVE_LOG_URI="${GCS_LIVE_LOG_URI:?}"
[ "${JOB}" = "proof" ] && GCS_OUT_URI="${GCS_OUT_URI%/}/job_${SLURM_JOB_ID}"  # one new prefix per proof job
STAGE="${W}/stage"; DATA="${STAGE}/data"; OUT="${W}/out"
mkdir -p "${STAGE}" "${DATA}" "${OUT}" "${W}/home" "${W}/cache/tmp" "${W}/xdgc" "${W}/mpl"
export HOME="${W}/home" TMPDIR="${W}/cache/tmp" XDG_CACHE_HOME="${W}/cache" XDG_CONFIG_HOME="${W}/xdgc" MPLCONFIGDIR="${W}/mpl"
export HF_HOME="${W}/cache/hf" HUGGINGFACE_HUB_CACHE="${W}/cache/hf/hub" TORCH_HOME="${W}/cache/torch" TRITON_CACHE_DIR="${W}/cache/triton"
export PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 TOKENIZERS_PARALLELISM=false
export MALLOC_ARENA_MAX=2 OMP_NUM_THREADS="${OMP_NUM_THREADS:-4}"
export PYTHONPATH="${W}/code"
LOG="${W}/job.log"
LIVE="${GCS_LIVE_LOG_URI%/}/job_${SLURM_JOB_ID}.log"
exec > >(tee -a "${LOG}") 2>&1
( while true; do sleep 60; gcloud storage cp "${LOG}" "${LIVE}" >/dev/null 2>&1; done ) &
MIRROR=$!
trap 'kill ${MIRROR} 2>/dev/null; sleep 1; gcloud storage cp "${LOG}" "${LIVE}" >/dev/null 2>&1' EXIT
ts() { date -u +%FT%TZ; }
fail() { echo "[$(ts)] B1PRIME_JOB_FAIL job=${JOB} stage=$1"; exit 1; }

PY="/project/community/jjyeung/45e92888780e/envs/e_sv/bin/python"
B0_HF_DIR="/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a"
GCS_DATA_BASE="gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1"
ROWS_URI="${GCS_DATA_BASE}/e05_v3n_r2_s2_nodt.jsonl"
ROWS_SHA="42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792"
ROWS_N=7289
K1_URI="${GCS_DATA_BASE}/k1_stage2_bundle.tar"
K1_SHA="069d04a0c9000ab9f22ee8e2a35821ae7800a34f07bc658d7b64ee99d46baa04"
ALLROWS_URI="${GCS_DATA_BASE}/e05_v3n_r2_all_verified.jsonl"
ALLROWS_SHA="fdeba5199e9ae49932ecb43c1ed8e77d1841471f5c213f019fe637248e4c656a"

echo "[$(ts)] B1PRIME_JOB_START job=${JOB} run=${RUN_ID} slurm=${SLURM_JOB_ID} host=$(hostname -s) cpus=${SLURM_CPUS_PER_TASK:-?} gpus=${CUDA_VISIBLE_DEVICES:-none}"
df -h /tmp | tail -1
"${PY}" -B -c 'import torch, transformers; print("[env] torch", torch.__version__, "transformers", transformers.__version__, "cuda", torch.cuda.is_available(), torch.cuda.device_count())'
sha256sum "${W}/code/b1prime/"*.py "${W}/code/b1prime/job_body.sh"

# Output prefix must be new (empty) so nothing earlier is overwritten.
if gcloud storage ls "${GCS_OUT_URI%/}/" >/dev/null 2>&1; then
  [ "${ALLOW_NONEMPTY_OUT:-0}" = "1" ] || fail "gcs_out_not_empty:${GCS_OUT_URI}"
fi

# 1. Rows: the one training file, verified by hash and row count before anything else runs.
ROWS="${DATA}/e05_v3n_r2_s2_nodt.jsonl"
gcloud storage cp "${ROWS_URI}" "${ROWS}" || fail rows_cp
GOT=$(sha256sum "${ROWS}" | awk '{print $1}'); N=$(grep -c . "${ROWS}")
echo "[$(ts)] B1PRIME_ROWS_FILE rows=${N} sha256=${GOT} expected_rows=${ROWS_N} expected_sha256=${ROWS_SHA} uri=${ROWS_URI}"
[ "${GOT}" = "${ROWS_SHA}" ] && [ "${N}" = "${ROWS_N}" ] || fail rows_hash

# 2. K1 training bundle (frames, GT, manifest, exclusion lists); same object the Spatial-V2 launchers stage.
gcloud storage cp "${K1_URI}" "${STAGE}/k1_stage2_bundle.tar" || fail k1_cp
KGOT=$(sha256sum "${STAGE}/k1_stage2_bundle.tar" | awk '{print $1}')
echo "[$(ts)] K1 sha256=${KGOT} pinned=${K1_SHA}"
[ "${KGOT}" = "${K1_SHA}" ] || fail k1_hash
tar -xf "${STAGE}/k1_stage2_bundle.tar" -C "${DATA}" || fail k1_extract
ls "${DATA}" | head -20
cd "${W}"

SCHED="${OUT}/sched"
SCHED_ARGS=(--data-root "${DATA}" --rows "${ROWS}" --tokenizer-dir "${B0_HF_DIR}" --code-root "${W}/code" --out-dir "${SCHED}")

upload_dir() {  # small result files only
  local src="$1" dst="$2"
  [ -d "${src}" ] || return 0
  find "${src}" -maxdepth 2 -type f -size -200M | while read -r f; do
    gcloud storage cp "${f}" "${dst%/}/${f#${src}/}" >/dev/null 2>&1 || echo "upload failed: ${f}"
  done
}

case "${JOB}" in
proof)
  ALL="${STAGE}/e05_v3n_r2_all_verified.jsonl"
  gcloud storage cp "${ALLROWS_URI}" "${ALL}" || fail allrows_cp
  AGOT=$(sha256sum "${ALL}" | awk '{print $1}')
  echo "[$(ts)] ALLROWS sha256=${AGOT} pinned=${ALLROWS_SHA} (read only for the Stage-3 row-order check; never trained on)"
  [ "${AGOT}" = "${ALLROWS_SHA}" ] || fail allrows_hash
  echo "[$(ts)] === 1. schedule + all-row data path ==="
  PIN=(); [[ "${EXPECT_SCHEDULE_SHA256:-}" =~ ^[0-9a-f]{64},[0-9a-f]{64}$ ]] && PIN=(--expect-schedule-sha256 "${EXPECT_SCHEDULE_SHA256}")
  OMP_NUM_THREADS=8 "${PY}" -B -m b1prime.schedule "${SCHED_ARGS[@]}" --spot-check 12 --stage3-order-file "${ALL}" ${PIN[@]+"${PIN[@]}"}; RC1=$?
  echo "[$(ts)] === 2. every training example ==="
  RC2=9; [ ${RC1} -eq 0 ] && { OMP_NUM_THREADS=1 "${PY}" -B -m b1prime.cpu_proof examples --schedule-dir "${SCHED}" --data-root "${DATA}" --tokenizer-dir "${B0_HF_DIR}" --procs $(( ${SLURM_CPUS_PER_TASK:-16} - 2 )); RC2=$?; }
  echo "[$(ts)] === 2b. visible views: selected anchors with invalid pose/depth (Spatial-V2 masks those views) ==="
  "${PY}" -B -m b1prime.cpu_proof validviews --schedule-dir "${SCHED}" --data-root "${DATA}" --rows "${ROWS}" --tokenizer-dir "${B0_HF_DIR}"; RC2B=$?
  echo "[$(ts)] === 3. B0 tensor names / trainable count ==="
  "${PY}" -B -m b1prime.cpu_proof b0keys --b0-dir "${B0_HF_DIR}"; RC3=$?
  echo "[$(ts)] === 4. tiny Qwen3.5 end-to-end trainer (CPU) ==="
  TINY="${W}/tiny_qwen35"
  "${PY}" -B -m b1prime.cpu_proof tinymodel --b0-dir "${B0_HF_DIR}" --out "${TINY}"; RC4=$?
  RC5=9; RC6=9; RC7=9; RC2B=${RC2B:-9}
  if [ ${RC1} -eq 0 ] && [ ${RC4} -eq 0 ]; then
    B1P_NO_DIST=1 OMP_NUM_THREADS=8 "${PY}" -B -m b1prime.train_b1prime --mode smoke --schedule-dir "${SCHED}" --data-root "${DATA}" \
      --hf-dir "${TINY}" --out-dir "${OUT}/tiny_smoke" --smoke-rows 4 --smoke-steps 25 --smoke-lr 1e-3 --smoke-warmup 2 \
      --expect-lm-trainable 0 --sharding none --device cpu --num-workers 2 --reload-rows 4; RC5=$?
    echo "[$(ts)] === 5. tiny full-mode replay, 2 ranks, FSDP2 over gloo (CPU) ==="
    OMP_NUM_THREADS=4 timeout 600 "${PY}" -B -m torch.distributed.run --standalone --nproc_per_node 2 -m b1prime.train_b1prime --mode full \
      --max-steps 3 --schedule-dir "${SCHED}" --data-root "${DATA}" --hf-dir "${TINY}" --out-dir "${OUT}/tiny_full_fsdp2" \
      --expect-lm-trainable 0 --sharding fsdp2 --device cpu --num-workers 1 --reload-rows 2 --allow-test-world; RC6=$?
    echo "[$(ts)] === 6. tiny full-mode replay, 1 process, no sharding (CPU) ==="
    B1P_NO_DIST=1 OMP_NUM_THREADS=8 "${PY}" -B -m b1prime.train_b1prime --mode full --max-steps 3 --schedule-dir "${SCHED}" \
      --data-root "${DATA}" --hf-dir "${TINY}" --out-dir "${OUT}/tiny_full_nodist" --expect-lm-trainable 0 --sharding none --allow-test-world \
      --device cpu --num-workers 2 --reload-rows 2; RC7=$?
  fi
  echo "[$(ts)] B1PRIME_CPU_PROOF rc_schedule=${RC1} rc_examples=${RC2} rc_validviews=${RC2B} rc_b0keys=${RC3} rc_tinymodel=${RC4} rc_tiny_smoke=${RC5} rc_tiny_full_fsdp2_gloo=${RC6} rc_tiny_full_nodist=${RC7}"
  upload_dir "${OUT}" "${GCS_OUT_URI}"
  # RC6 (FSDP2 on CPU/gloo) is informational: torch 2.6 FSDP2 has no CPU stream support; FSDP2 is proven on GPU only.
  [ ${RC1} -eq 0 ] && [ ${RC2} -eq 0 ] && [ ${RC2B} -eq 0 ] && [ ${RC3} -eq 0 ] && [ ${RC5} -eq 0 ] && [ ${RC7} -eq 0 ] || exit 3
  ;;
smoke|full)
  [ -n "${EXPECT_SCHEDULE_SHA256:-}" ] || fail no_schedule_pin
  OMP_NUM_THREADS=8 "${PY}" -B -m b1prime.schedule "${SCHED_ARGS[@]}" --expect-schedule-sha256 "${EXPECT_SCHEDULE_SHA256}" || fail schedule
  gcloud storage cp "${SCHED}/schedule_report.json" "${GCS_OUT_URI%/}/schedule_report.json" >/dev/null 2>&1 || true
  NG="${NGPUS:-4}"
  TRAIN_ARGS=(--schedule-dir "${SCHED}" --data-root "${DATA}" --hf-dir "${B0_HF_DIR}" --out-dir "${OUT}/run" --gcs-out "${GCS_OUT_URI}"
              --num-workers "${NUM_WORKERS:-6}" --reload-rows "${RELOAD_ROWS:-8}")
  [ -n "${LM_LR:-}" ] && TRAIN_ARGS+=(--lm-lr "${LM_LR}")
  TRAIN_ARGS+=(--expect-schedule-sha256 "${EXPECT_SCHEDULE_SHA256}" --rows-sha256 "${ROWS_SHA}")
  if [ "${JOB}" = "smoke" ]; then
    echo "[$(ts)] === timing: full-LM-scope forward+backward per pass, 1 GPU, bf16, no optimizer ==="
    "${PY}" -B -m b1prime.train_b1prime --mode timing --schedule-dir "${SCHED}" --data-root "${DATA}" --hf-dir "${B0_HF_DIR}" \
      --out-dir "${OUT}/timing" --timing-passes "${TIMING_PASSES:-12}" || echo "[$(ts)] timing failed (non-fatal)"
    echo "[$(ts)] === smoke: FSDP2 world 1, scope ${SMOKE_SCOPE:-last4}, ${SMOKE_STEPS:-40} steps on ${SMOKE_ROWS:-8} rows ==="
    "${PY}" -B -m torch.distributed.run --standalone --nproc_per_node 1 -m b1prime.train_b1prime --mode smoke "${TRAIN_ARGS[@]}" \
      --trainable-scope "${SMOKE_SCOPE:-last4}" --smoke-rows "${SMOKE_ROWS:-8}" --smoke-steps "${SMOKE_STEPS:-40}" \
      --smoke-lr "${SMOKE_LR:-1e-5}" --smoke-warmup 5; RC=$?
  else
    echo "[$(ts)] === full: ${NG} GPUs, phases 1,2 ==="
    [ -n "${RESUME_PHASE1_URI:-}" ] && {  # a .../phase1 prefix written by an earlier run of this recipe
      mkdir -p "${STAGE}/phase1"
      gcloud storage cp "${RESUME_PHASE1_URI%/}/phase1_done.json" "${STAGE}/phase1/phase1_done.json" || fail resume_manifest_cp
      gcloud storage cp "${RESUME_PHASE1_URI%/}/model_fp32.safetensors" "${STAGE}/phase1/model_fp32.safetensors" || fail resume_cp
      TRAIN_ARGS+=(--resume-phase1 "${STAGE}/phase1/model_fp32.safetensors"); }
    "${PY}" -B -m torch.distributed.run --standalone --nproc_per_node "${NG}" -m b1prime.train_b1prime --mode full "${TRAIN_ARGS[@]}"; RC=$?
  fi
  echo "[$(ts)] B1PRIME_TRAIN_END job=${JOB} rc=${RC}"
  upload_dir "${OUT}/run" "${GCS_OUT_URI%/}/run_small"
  exit ${RC}
  ;;
*) fail "unknown_job:${JOB}";;
esac
