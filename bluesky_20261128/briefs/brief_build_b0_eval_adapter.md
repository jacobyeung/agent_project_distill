# Lane: `spatial_v2_v11/build_b0_eval_adapter` — Add Matched `--hf-baseline-dir` (`B0` `Qwen3.5-9B`) Zero-Tool Adapter + `dev_twins` Support to `eval_7bench_qa.py` & `orchard_eval_qa_launch.sh`

## Goal
Enable `spatial_v2/eval_7bench_qa.py` and `spatial_v2/orchard_eval_qa_launch.sh` to evaluate a vanilla HuggingFace baseline (`B0` = `Qwen3.5-9B` at `/project/community/jjyeung/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a`) under the **EXACT SAME** 16-view frame sampling (`resolve_eval_media`), prompt template, `NoExternalCallsGuard`, parser, scorer, and 4-GPU shard-merge harness as `Spatial-V2 v1.1`, plus support `dev_twins` (`1,081` items).

## Exact Tasks (ZERO Touch to `work_vla_libero_s2/` or `work_nav_e2e_vla/`, ZERO Orchard Jobs, ZERO Git, ZERO Deletions!)
1. **Add `HFBaselineAdapter` (`--hf-baseline-dir`) in `spatial_v2/eval_7bench_qa.py`:**
   - Add CLI arg `--hf-baseline-dir` on `run` (and matching optional `--expected-hf-baseline-id` / `--hf-baseline-dir` awareness on `merge`, mutually exclusive with `--bundle-dir`).
   - Load the HF VLM (`AutoModelForImageTextToText` / `Qwen3_5ForConditionalGeneration` with `local_files_only=True`, `torch_dtype=dtype`, `device_map=None` -> `.to(device)` — verify compatibility under BOTH `transformers 5.12.1` AND `transformers 5.3.0`!).
   - Build inputs from the **EXACT SAME** `resolve_eval_media` sampled frames (`num_views`, `32`-anchor PTS grid, pinned `egoexo4d_2ab` exo refs!) and the **EXACT SAME** question prompt text as `build_zero_tool_eval_inputs`, formatted via the model's `AutoProcessor` (`apply_chat_template` with PIL images + prompt text, greedy `do_sample=False`, `max_new_tokens=args.max_new_tokens`) wrapped in the **EXACT SAME** `NoExternalCallsGuard`!
   - Record `"model_source": "hf_baseline"`, `"hf_baseline_dir": str(...)`, `"hf_model_id": ...`, `"bundle_sha256": None` (or explicit `"hf_baseline_config_sha256"`) in shard receipts & `merged_receipt.json` so `merge` enforces identical baseline identity across shards and NEVER confuses a `B0` baseline with a sealed `Spatial-V2` bundle!
   - Also record `toolchain_calls_count` (and unique basenames) from `NoExternalCallsGuard.toolchain_calls` into shard + merged receipts (for complete zero-tool auditability!).
   - Add `dev_twins` (`expected_count=1081`) to `BENCHMARKS` (check `/scratch/jjyeung/stage3_eval_assets/dev_twins.jsonl` first 3 lines so its `media` fields resolve cleanly against `k1_stage2_bundle.tar` / `frames/` under `resolve_eval_media`!).
2. **Update `spatial_v2/orchard_eval_qa_launch.sh`:**
   - Support `HF_BASELINE_DIR` mode (when `HF_BASELINE_DIR` is set and `GCS_BUNDLE_URI` is empty): skip `GCS_BUNDLE_URI`/`EXPECTED_BUNDLE_SHA256` checks, resolve symlinked HF snapshot cleanly (`cp -rL` or read-only load with `HF_HUB_OFFLINE=1` + `TRANSFORMERS_OFFLINE=1`, zero writes to `/project`!), pass `--hf-baseline-dir` to `eval_7bench_qa run` and `merge`, and keep sealed-bundle mode 100% fail-closed when `HF_BASELINE_DIR` is unset!
   - Support `dev_twins` in `BENCHMARKS` (stage `k1_stage2_bundle.tar` from `GCS_DATA_BASE` when `has_bench dev_twins`, and allow `dev_twins` in the benchmark allowlist!).
   - Verify `bash -n spatial_v2/orchard_eval_qa_launch.sh`.
3. **Add unit tests in `spatial_v2/tests/test_stage3_eval.py`:**
   - Test `HFBaselineAdapter` with a tiny synthetic HF VLM (or tiny `Qwen3_5ForConditionalGeneration` + stub processor) through `cmd_run` + `cmd_merge` verifying `model_source == "hf_baseline"`, `tool_calls == 0`, `toolchain_calls_count` logged, and exact score parity.
   - Test `dev_twins` item loading + media resolution against `dev_twins.jsonl`.
4. **Sync to `trinity-2-28.ib`, Run Dual-Env CPU Pytest, and Cleanly Repack/Verify `spatial_v2_code_s3_v11.tar.zst`:**
   - Sync edited `spatial_v2/` files to `trinity-2-28.ib` (verify `md5sum`).
   - Run `spatial_v2/tests/test_stage3_eval.py` (`CUDA_VISIBLE_DEVICES=""`) under BOTH `p1cpu` (`5.12.1`) AND `tf530` (`5.3.0`).
   - **NEVER pipe `2>&1` into `zstd` or `tar`!** Write `.new`, verify `zstd -dc ... | tar -tf -` exits `0`, `cp -n` old tar to `*.prev_m8`, `mv` `.new` into place, compute `.sha256`, upload `spatial_v2_code_s3_v11.tar.zst{,.sha256}` to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, and re-download to `/tmp/verify_s3_tar_$$` to verify `sha256sum -c` + `zstd -dc | tar -tf -`!
5. Write concise receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_build_b0_eval_adapter.md` and report back in `<= 12` lines.

## Hard Constraints
- **DO NOT touch `work_vla_libero_s2/` or `work_nav_e2e_vla/` or their GCS tarballs.**
- **ZERO Orchard/Slurm submissions, ZERO GPU use on `2-28`, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
