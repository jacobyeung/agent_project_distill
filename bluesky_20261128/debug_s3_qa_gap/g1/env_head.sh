for v in $(compgen -v | grep -E '^(M544_|HF_|GCS_|EXPECTED_|EVAL_|ARM$|CODE_|WORK_ROOT$|STAGE_ROOT$|E_SV$|PYTHON_BIN$|PYTHONPATH$|DA3_|TOKENIZER_PATH$|NUM_|DTYPE$|INPUT_BUILDER$|MAX_NEW_TOKENS$|BENCHMARKS$|SHARD_STAGGER_S$|MIN_FREE_TMP_GIB$|SKIP_TMP_SPACE_CHECK$|RUN_ID$|ORCH_|SBATCH_EXTRA$)'); do unset "$v"; done
export RUN_ID=dbg_s3qa_g1_s2parent_slice_v1 \
  GCS_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/consolidated_bundle \
  EXPECTED_BUNDLE_SHA256=5529a5a3cf663e956210cb0927dbcc86b27595812e64df3537e83b9716f07385 \
  MAX_NEW_TOKENS=32 \
  NUM_SHARDS=1 \
  BENCHMARKS=vsi5130,dsi \
  GCS_MANIFESTS_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/debug_s3_qa_gap/g1_manifests_v1 \
  EVAL_EXTRA_ARGS=--allow-count-mismatch \
  GCS_EXTRA_CODE_TAR= \
  GCS_OUT_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/debug_s3_qa_gap/g1_s2parent_slice_v1 \
  GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/debug_s3_qa_gap/live_logs/g1_s2parent_slice_v1 \
  SBATCH_EXTRA="-J a15_dbg_g1s2 -A mt01 -p general -q general_qos --gpus-per-node=1 -c 16 --mem=256G --time=01:00:00 --no-requeue"
