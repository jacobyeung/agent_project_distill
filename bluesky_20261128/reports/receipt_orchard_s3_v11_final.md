# Receipt: Orchard Stage-3 `s3_v11_final` (job `178221`) — ACCEPTED

Written 2026-12-01 01:01 EST by lane `spatial_v2_v11/s3_seal_eval6_general` (trinity-2-18). Small files are in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s3_v11_final/`: `run_summary.json`, `manifest.json`, `dtype_manifest.json`, `model_config.json`, `model_consolidated.safetensors.sha256`, `cold_reload_receipt.json`, `config_summary.json`, `live_state_digest.json`, `train_log.jsonl`. No weights were downloaded. [V] = verified by command output.

## Verdict
ACCEPTED. Sealed Spatial-V2 v1.1 checkpoint: **`EXPECTED_BUNDLE_SHA256=9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad`**. The six-benchmark evaluation, job `178317`, was submitted with this hash at 2026-12-01 00:59:49 EST (`logs/s3_v11_final_eval6_submit.txt`).

## 1. Slurm [V]
- `sacct`: **COMPLETED 0:0**. Elapsed **02:33:41** (22:25:14 to 00:58:55 Orchard local time) on `orchard-community-2`, with 4x H100 and FSDP2.
- Batch `MaxRSS` was **182,862,804 K = 174.4 GiB of 512 GiB**. This figure is the cgroup accounting, which includes file cache. Rank-0 host RSS peaked at 3.81 GiB, and the logged cgroup memory peaked at 101.9 GiB.

## 2. Hash and seal [V]
- The weights SHA-256 `9d0dbf45…c77ad` agrees across six sources: `consolidated_bundle/manifest.json` `weights_sha256` (the object the Stage-3 launcher checks), `dtype_manifest.json` `weights_sha256` (the object the eval code checks), the `.sha256` sidecar, `cold_reload_receipt.json`, `run_summary.json` `export.weights_sha256` and `manifest.weights_sha256`. The job log also prints `Verified GCS upload (43281614608 bytes, sha256=9d0dbf45…)` at 05:58:52Z.
- GCS: `gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/consolidated_bundle/model_consolidated.safetensors` is **43,281,614,608 B**. The prefix also holds `manifest.json`, `dtype_manifest.json`, `model_config.json`, `tokenizer/` and the sidecar.
- The parent is Stage-2 `5529a5a3…7385` (`parent_optimizer_steps=1000`), and Stage-3 ran `optimizer_steps=600`. `warm_load_mode=strict_minus_new_aux_head`.
- **`da3_metric_exported=false`** in both the manifest and the cold reload. **72/72 FP32 GDN** in the manifest and the cold reload (`verified_fp32_count=72`). `external_tool_calls_at_inference=false`. `tiny=false`.
- Frozen base vision: `base_vision_trainable_params=0` at step 0 and at the end. `base_vision_sha256` `f8f79e0e…87ed` is the same at step 0 and at the end (`match=true`). Vision LoRA-B max went from 5.93e-4 to 1.14e-3, so the LoRA trained.
- Cold reload (offline, fresh process, FP32): **`ok=true`**, `state_digest_match_live=true`, `kv_cache_vs_full_max_abs_diff=2.48e-05`, `prefill_vs_forward_max_abs_diff=2.48e-05`.
- Data: 4,641 E05 QA rows (`EXPECT_E05_ROWS` met) plus 1,547 replay rows (replay fraction 0.25). The dev_twins 30-scene exclusion was applied: 835 QA rows dropped, and the exclusion file has sha `df4a686d…`.

## 3. Training [V] (`train_log.jsonl`, 600 rows, all losses and grad norms finite)

| step | total | lm | geo | qmg | zhi | aux_slot | grad_norm |
|---|---|---|---|---|---|---|---|
| 1 | 2.407 | 0.217 | -0.028 | 4.143 | 0.151 | 0.504 | 6.68 |
| 150 | 2.443 | 0.343 | -0.045 | 4.101 | 0.115 | 0.303 | 6.47 |
| 300 | 1.833 | 0.223 | -0.152 | 3.209 | 0.130 | 0.596 | 7.34 |
| 450 | 2.794 | 0.135 | 0.370 | 4.379 | 0.135 | 0.293 | 5.99 |
| 600 | 2.518 | 0.245 | 0.001 | 4.289 | 0.103 | 0.480 | 7.58 |

- Loss on single steps is noisy. The 50-step window means are 2.905 for steps 1–50, 2.327 for steps 276–325, and 2.347 for steps 551–600, so loss fell in the first half and stayed flat in the second.
- Peak VRAM was **51.79 GiB allocated / 68.52 GiB reserved** per rank (rank 0). The step time was about 14 s, ranging from 7.6 to 18.5 s/step in the watchdog.
