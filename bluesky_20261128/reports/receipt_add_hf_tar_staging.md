# Receipt: HF_BASELINE_TAR staging in orchard_eval_qa_launch.sh (2026-11-29)
1. Edited only `spatial_v2/orchard_eval_qa_launch.sh` (backup `orchard_eval_qa_launch.sh.prev_tar`); no .py, Git, deletion, Orchard or GPU use.
2. New env: `HF_BASELINE_TAR`, `HF_BASELINE_TAR_SUBDIR` (extracts only that member), `HF_BASELINE_CONFIG_DIR`; `HF_MODEL_ID` is required.
3. It extracts to `${STAGE_ROOT}/hf_baseline_tar/`, then moves `model.safetensors.index.json` + `model-*.safetensors` into `${STAGE_ROOT}/hf_baseline/<basename HF_MODEL_ID>`, and `cp -nL`s only the 11 listed metadata files (the m544 index and shards are never overwritten).
4. It requires config.json, tokenizer.json, the index and at least 1 shard, then reuses the HF-mode `run`/`merge` args (`--hf-baseline-dir` + `--hf-model-id`). `MAX_NEW_TOKENS` defaults to 128 as in HF mode.
5. Conflicts fail closed: GCS_BUNDLE_URI, EXPECTED_BUNDLE_SHA256, HF_BASELINE_DIR, a missing HF_MODEL_ID and a missing config dir were all tested. The HF_BASELINE_DIR and bundle code paths are unchanged.
6. Local tests: `bash -n` OK; a synthetic tar + config dir kept the m544 index (IDX_M544) and copied config.json/tokenizer.json, with the base index left out.
7. trinity-2-28 `test_stage3_eval.py`: p1cpu (5.12.1) 74 passed; tf530 (5.3.0) 74 passed. Logs: 2-28:/scratch/jjyeung/add_hf_tar_20261129/{p1cpu,tf530}.log.
8. The tar was repacked from the current GCS object (m9, sha 7ce652a9…) with the same 54 members in the same order; only the launcher changed.
9. Uploaded `stage2_data_v1/spatial_v2_code_s3_v11.tar.zst` (sha 8a0e72fd329429b41758903fa5fa2b1f7c31aae7cdfa56a3193b359a3403a24e), plus `.sha256`. The old tar and sidecar are kept as `*.prev_m10`.
10. Re-download passed `sha256sum -c`, `zstd -dc | tar -tf -` (rc 0) and a byte match. Used only gcloud_orchard.sh.
