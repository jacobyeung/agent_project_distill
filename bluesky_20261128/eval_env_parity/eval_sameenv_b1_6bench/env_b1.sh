# Clear every inherited variable the helper, staging step or eval launcher reads, then set ours explicitly.
for v in $(compgen -v | grep -E '^(M544_|HF_|GCS_|EXPECTED_|EVAL_|ARM$|CODE_|WORK_ROOT$|STAGE_ROOT$|E_SV$|PYTHON_BIN$|PYTHONPATH$|DA3_|TOKENIZER_PATH$|NUM_|DTYPE$|INPUT_BUILDER$|MAX_NEW_TOKENS$|BENCHMARKS$|SHARD_STAGGER_S$|MIN_FREE_TMP_GIB$|SKIP_TMP_SPACE_CHECK$|RUN_ID$|ORCH_|SBATCH_EXTRA$)'); do unset "$v"; done
export RUN_ID=b1_sameenv_6bench_20261130 \
  ARM=N1 \
  M544_GCS_PREFIX=gs://cmu-gpucloud-jjyeung/q8/8865619b/469ddece_mstop.tar \
  M544_STAGE_DIR=/tmp/m544_b1 \
  HF_BASELINE_TAR=/tmp/m544_b1/mstop.tar \
  HF_BASELINE_TAR_SUBDIR=m544/full_weights \
  HF_BASELINE_CONFIG_DIR=/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a \
  HF_MODEL_ID=B1/m544_spatial_sft \
  EXPECTED_HF_BASELINE_ID=8f8d059a42e526f53ea656163fc799e7c6d71f6de92bb297e537b3afb84b3ea2 \
  HF_THINK_MODE=nothink \
  HF_PROCESSOR=image_only \
  HF_FORMAT_INSTRUCTION=1 \
  HF_PREFILL_ANSWER=0 \
  MAX_NEW_TOKENS=256 \
  NUM_SHARDS=1 \
  BENCHMARKS=vsi5130,revsi999,vsti450,dsi,egoexo4d_2ab,dev_twins \
  GCS_EXTRA_CODE_TAR= \
  GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/b1_6bench \
  GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/live_logs/b1_6bench \
  SBATCH_EXTRA="-J a15_b1_sameenv6 -A mt01 -p general -q general_qos --gpus-per-node=1 -c 16 --mem=128G --time=08:00:00 --no-requeue"
