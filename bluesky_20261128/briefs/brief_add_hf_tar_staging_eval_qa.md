# Lane: `spatial_v2_v11/add_hf_tar_staging_eval_qa` — Support Tarred HF Baseline Weights (`B1` `m544`) on Node-Local `/tmp` in `orchard_eval_qa_launch.sh`

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/orchard_b1_m544_path_20261129.md`.
`B1` (`m544`) lives read-only on Orchard at `/project/community/jjyeung/okh7/i_bb09a77d/m.tar` (member dir `ap/8865619b/runs/469ddece/m544/full_weights/`: `model-0000{1..5}-of-00005.safetensors`, `model.safetensors.index.json`, `full_weights.json`), without `config.json`/`tokenizer*`/`preprocessor_config.json`/`chat_template.jinja`.

## Exact Tasks (ZERO Orchard Jobs, ZERO Git, ZERO Deletions!)
1. **Add optional `HF_BASELINE_TAR` + `HF_BASELINE_TAR_SUBDIR` + `HF_BASELINE_CONFIG_DIR` support in `spatial_v2/orchard_eval_qa_launch.sh`:**
   - When `HF_BASELINE_TAR` is set (and `GCS_BUNDLE_URI` is empty):
     - Treat as HF baseline mode (mutually exclusive with `GCS_BUNDLE_URI`, `EXPECTED_BUNDLE_SHA256`, and `HF_BASELINE_DIR`).
     - Require `HF_BASELINE_CONFIG_DIR` (e.g., `/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a` or `/project/community/jjyeung/orch_qwen_stage/qwen35_9b_model`) and `HF_MODEL_ID` (e.g., `B1/m544_spatial_sft`).
     - Extract `HF_BASELINE_TAR` (only `${HF_BASELINE_TAR_SUBDIR}` if set!) into `${STAGE_ROOT}/hf_baseline_tar/` on node-local `/tmp` (zero writes to `/project`!), flatten/locate `model.safetensors.index.json` + `model-*.safetensors` into `${HF_STAGE_DIR}`, and copy ONLY missing non-weight metadata files (`config.json`, `generation_config.json`, `preprocessor_config.json`, `video_preprocessor_config.json`, `chat_template.jinja`, `tokenizer.json`, `tokenizer_config.json`, `vocab.json`, `merges.txt`, `special_tokens_map.json`, `added_tokens.json`) via `cp -nL` from `${HF_BASELINE_CONFIG_DIR}` so **`m544`'s `model.safetensors.index.json` and shards are NEVER overwritten!**
     - Verify `config.json`, `tokenizer.json`, `model.safetensors.index.json`, and at least 1 `model-*.safetensors` shard exist in `${HF_STAGE_DIR}`, then run the exact same HF mode `eval_7bench_qa run` & `merge` (`--hf-baseline-dir "${HF_STAGE_DIR}" --hf-model-id "${HF_MODEL_ID}"`)!
   - Keep `HF_BASELINE_DIR` mode and sealed-bundle mode 100% unchanged!
2. **Test locally (`bash -n` + fake tiny tar test):**
   - Run `bash -n spatial_v2/orchard_eval_qa_launch.sh` and test the `HF_BASELINE_TAR` staging + `cp -nL` logic locally with a tiny synthetic tar + config dir (verifying `m544`'s `model.safetensors.index.json` is preserved, `config.json`/`tokenizer.json` are copied, and conflicting `GCS_BUNDLE_URI` fails closed!).
3. **Sync to `trinity-2-28.ib`, run `test_stage3_eval.py` (`p1cpu` + `tf530`), and cleanly rebuild + `zstd -dc | tar -tf -` verify + upload `spatial_v2_code_s3_v11.tar.zst` + `.sha256` to GCS:**
   - Keep old tar as `*.prev_m10` (NEVER pipe `2>&1` into `zstd`/`tar`!). Re-download & verify `sha256sum -c` + `zstd -dc | tar -tf -`.
4. Write a concise 10-line receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_add_hf_tar_staging.md` and report back in `<= 10` lines.

## Hard Constraints
- **DO NOT touch any `.py` files, `work_vla_libero_s2/`, or `work_nav_e2e_vla/`.**
- **ZERO Orchard/Slurm submissions, ZERO GPU use on `2-28`, ZERO deletions (`rm`, `rmdir`, `unlink`), ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
