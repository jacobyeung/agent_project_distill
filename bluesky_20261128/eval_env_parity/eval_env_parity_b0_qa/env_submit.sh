export RUN_ID=b0_envparity_vsti450_revsi999_20261130 \
  HF_BASELINE_DIR=/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a \
  HF_THINK_MODE=nothink \
  HF_PROCESSOR=image_only \
  HF_FORMAT_INSTRUCTION=1 \
  HF_PREFILL_ANSWER=1 \
  MAX_NEW_TOKENS=32 \
  NUM_SHARDS=1 \
  BENCHMARKS=vsti450,revsi999 \
  GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/b0_vsti450_revsi999 \
  GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval_env_parity_20261130/live_logs/b0_vsti450_revsi999 \
  SBATCH_EXTRA="-J a15_b0_parity -A mt01 -p general -q general_qos --gpus-per-node=1 -c 16 --mem=128G --time=01:30:00 --no-requeue"
