# Receipt: B0 HF-baseline adapter + `dev_twins` in the zero-tool QA eval (2026-11-29)

Lane `spatial_v2_v11/build_b0_eval_adapter`. No Orchard or Slurm jobs, no GPU use, no deletions, no Git. `work_vla_libero_s2/`, `work_nav_e2e_vla/` and their tarballs were not touched.

## 1. `spatial_v2/eval_7bench_qa.py`
- **Mode switch.** `run` takes exactly one of `--bundle-dir` / `--hf-baseline-dir` (argparse mutex). HF mode refuses `--expected-bundle-sha256`, `--mock-model`, `--input-builder` and `--tokenizer-path`. New flags: `--hf-model-id`, `--expected-hf-baseline-id` (64-hex identity, `Org/Name`, or `Org/Name@rev`), `--hf-think-mode {nothink,strip}`, `--hf-processor {auto,image_only}`, `--hf-image-size` (default 320).
- **`HFBaselineAdapter` (:858).** Each item goes through the same `select_zero_tool_eval_views` as the bundle builder (resolver, 32-anchor grid, transforms, pinned and contact anchors, prompt text). The selected views become PIL images, resized exactly like `rgb_qwen`. They go into one user turn (`[image]*16 + prompt`) through the processor chat template, then a greedy `generate` (`do_sample=False`, `num_beams=1`) inside the same `NoExternalCallsGuard`.
  - **Think mode.** The default `nothink` uses the template's `enable_thinking=False` stub. `strip` gives the bundle's training prefix instead.
  - **`mm_token_type_ids`.** It is always passed. 5.12.1 raises without it, and 5.3.0 silently falls back to 1-D RoPE.
- **Model loading.** `load_hf_baseline` (:1080) calls `AutoModelForImageTextToText.from_pretrained(local_files_only=True, dtype=..., device_map=None)`, then `.to(device)` and `.eval()`. It falls back to `torch_dtype` on `TypeError`.
- **Processor.** `AutoProcessor` is tried first. If it raises `ImportError` (Qwen3.5's video processor needs torchvision, which neither CPU env has), the code falls back to `ImageOnlyVLProcessor` (:991). That class uses the snapshot's own tokenizer, chat template and image processor (`Qwen2VLImageProcessorPil` on 5.12.1, `Qwen2VLImageProcessor` on 5.3.0). It expands the pad tokens the same way `Qwen3VLProcessor` does.
- **Receipts.**
  - Shard and merged receipts carry `model_source` (`hf_baseline` / `bundle` / `mock`), `bundle_sha256: null` for HF runs, and `model_identity_sha256`.
  - HF runs also record `hf_baseline_dir`, `hf_model_id`, `hf_revision`, `hf_baseline_config_sha256`, `hf_generation` (processor implementation, think mode, image size, dtype) and `runtime_versions`.
  - Every receipt, sealed bundles included, now has `zero_tool.toolchain_calls_count` and `zero_tool.toolchain_binaries`.
  - The identity hash covers the config, index, processor, tokenizer and chat-template files plus the shard names and sizes. The 18 GB of weights are not hashed.
- **Merge checks.** Merge fails closed on:
  - mixed `model_source` or identity across shards;
  - `--expected-bundle-sha256` against HF shards, or HF checks against bundle shards;
  - an identity mismatch (`--expected-hf-baseline-id`, or a hash recomputed from `--hf-baseline-dir`);
  - differing `hf_generation` across shards.
- **`dev_twins`.** Added to `BENCHMARKS` with `expected_count=1081` (:62). The rows carry `media.canonical_scene` and resolve through the existing K1 branch.

## 2. `spatial_v2/stage3_data.py`
- `select_zero_tool_eval_views` (:1121) is the model-independent half of `build_zero_tool_eval_inputs`, moved out verbatim. The bundle builder now calls it, so bundle behaviour is unchanged and all 63 previous tests pass.
- Added `load_selected_view_images` and `zero_tool_eval_media_meta`.

## 3. `spatial_v2/orchard_eval_qa_launch.sh`
- **HF mode** (:173) runs when `HF_BASELINE_DIR` is set and `GCS_BUNDLE_URI` is empty.
  - Setting both, or setting `EXPECTED_BUNDLE_SHA256` in HF mode, is fatal.
  - With the default `HF_BASELINE_COPY=1`, the snapshot is copied with `cp -rL` to `/tmp/.../hf_baseline/models--Qwen--Qwen3.5-9B/snapshots/<rev>`, so the hub id and revision survive. `/project` is only read.
  - `HF_MODEL_ID` is derived from the hub path when unset.
  - `run` and `merge` both get `--hf-baseline-dir`; merge recomputes the identity.
- **Bundle mode** keeps its original checks.
- **`dev_twins`** is in the benchmark allowlist. When it is requested, the launcher stages `GCS_K1_TAR` (`k1_stage2_bundle.tar`, 6.96 GB, sha-verified) and extracts only `manifest_train_clean.json` and `frames/` into `media/k1_tree/` (:375). `gt/` and `exclusions/` are never extracted.
- **Checks.** `bash -n` passes. Eight local guard cases all fail closed as intended: both modes set, bundle SHA in HF mode, missing `config.json`, neither mode, bad think mode, unknown benchmark, and `dev_twins` accepted in both modes. The submit helper already forwards env through `--export=ALL`.

## 4. Tests (`spatial_v2/tests/test_stage3_eval.py`, 5 new)
- `test_dev_twins_registered_all_rows_load_and_resolve`: all 1,081 rows load gold-free, and the `media_preflight` result is exactly `{dev_twins:frames: 1081}` against `k1_tree`.
- `test_hf_baseline_adapter_stub_run_merge_receipts_and_fail_closed`: stub VLM through `cmd_run` and `cmd_merge`. 1-shard and 2-shard tables are equal and scores are exact (MCQ 2/4, MRA 0.9/0.0). It checks `tool_calls == 0`, `toolchain_calls_count == 6` (`gcc` from a fake Triton frame), that the rendered prompt contains the bundle builder's prompt text, and every fail-closed path.
- `test_hf_baseline_think_modes_and_tool_marker_output`.
- `test_hf_view_images_match_bundle_rgb_qwen_with_transforms`: HF images equal `rgb_qwen` bit-exactly under none, `hflip`, and `reverse+hflip`.
- `test_hf_baseline_tiny_qwen35_real_processor_cmd_run_merge`: a real tiny `Qwen3_5ForConditionalGeneration` with the real Qwen3.5 tokenizer and processor files. It checks:
  - `cmd_run` + `cmd_merge` with 1 and 2 shards give identical greedy predictions;
  - `pixel_values` equal the Qwen2-VL-patchified `rgb_qwen` (atol 1e-6), with `grid_thw` `[1,20,20]` and 800 image tokens.
- The processor test fixture is at `trinity-2-28:/scratch/jjyeung/stage3_eval_assets/qwen35_processor/` (22 MB). It was copied from `work_vla_where_cache/m544_full_weights`; `SPATIAL_V2_QWEN35_PROCESSOR_DIR` overrides it.

## 5. Verification
- Synced to `trinity-2-28.ib`. md5 matches on both ends:

| file | md5 |
|---|---|
| `eval_7bench_qa.py` | `17f0f2ad27675f1dea09fa7fcb2736ff` |
| `stage3_data.py` | `a05fa48e8eccad2958edb7ff24c83bdf` |
| `orchard_eval_qa_launch.sh` | `53d5163aa0854e906a93baf6475606a7` |
| `test_stage3_eval.py` | `85b1b5d356a191ecda6cafb71c4ab6b3` |

- The remote pre-edit files matched the local pre-edit copies. Those copies are in `/scratch/jjyeung/b0_eval_adapter_20261129/orig/` (trinity-2-18).
- CPU pytest (`CUDA_VISIBLE_DEVICES=""`, trinity-2-28, 0 skipped):

| env | `test_stage3_eval.py` | `test_stage3_core.py` |
|---|---|---|
| p1cpu (transformers 5.12.1) | 68 passed | 21 passed |
| tf530 (transformers 5.3.0) | 68 passed | 21 passed |

- Logs are in `trinity-2-28:/scratch/jjyeung/b0_eval_adapter_20261129/pytest_*.log`.
- **Code tar.**
  - Before the upload, GCS, the local file and the sidecar all matched `49294791…`, so no concurrent upload had happened.
  - The repack kept the identical 54-member list and refreshed only my 4 files; no other member differs from the working tree.
  - The `.new` file passed `zstd -dc | tar -tf -` (rc 0) before it replaced the old tar. The old tar and sha are kept as `bluesky_20261128/logs/*.prev_m8`.
  - Uploaded with `gcloud_orchard.sh` to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst` (415,085 B), sha256 `670e8c4e9f179725ab3eb991461c474cdd8067e4d67cbdde3303f2c819233c9a`.
  - Re-downloaded to `/tmp/verify_s3_tar_97096` (trinity-2-18): `sha256sum -c` OK, and `tar -tf` gives 54 members (rc 0).

## Open risks
- **AutoProcessor path not exercised.** No local env has torchvision, so only the `image_only` fallback ran, and it is bit-exact. On Orchard, if `e_sv` has torchvision, `auto` uses the fast `AutoProcessor` instead. Set `HF_PROCESSOR=image_only` to keep the verified path.
- **Think-mode default.** `HF_THINK_MODE=nothink` is the fair vanilla baseline (Qwen's documented non-thinking mode). `strip` reproduces the bundle's exact chat prefix, but with 32 new tokens a vanilla Qwen3.5 would likely spend them on `<think>`. The orchestrator should pick one before launch.
- **Untested on real hardware.** H100 memory and speed for 16×100 visual tokens per item at bf16 are unknown. B0 uses HF's own dtype handling, so its GatedDeltaNet tensors are not forced to FP32 the way Spatial-V2's are. The Orchard snapshot's processor files were not compared against the m544 fixture.
- **G3 gate.** `eval_g3_gate.py` reuses `add_model_args`, so it now parses `--hf-baseline-dir` without supporting it. It still needs `--bundle-dir` in practice.
- **`rm_guard` false positive.** It queued one of my inline patch commands as row 834 of `/home/jjyeung/agent_project/agent/PENDING_USER_COMMANDS.md` (it matched an `rm -f` inside the launcher text I was writing). The row is obsolete: never run it. The launcher contains no `rm`.
- **Stray verification copy.** `/tmp/verify_s3_tar_97096` on trinity-2-18 was left in place (not deleted).
