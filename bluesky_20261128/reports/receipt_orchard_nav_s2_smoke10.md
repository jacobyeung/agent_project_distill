# Receipt: Orchard Stage-4b Spatial-V2 nav bridge, 10-step hardware smoke (`nav_s2_v11_smoke10_r1`)

**Verdict: PASS.** Job `177306` finished `COMPLETED 0:0` and passed all five checks. Submitted once; no retries.
Two observations are listed at the end. Neither blocks the run.

- Run: `RUN_ID=nav_s2_v11_smoke10_r1`, `STEPS=10`, `SEED=17`, `WARMUP_STEPS=3`. Submitted via `spatial_v2/orchard_submit_gcs.sh nav_s2` with `-J a15_nav2_sm10 --time=02:00:00`. The dry run was clean.
- Input bundle: `gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_smoke10/consolidated_bundle`
- Code tars (SHA-256 verified on the node): `nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` and `spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst`
- Preflight: Orchard had no active `advanced` or `general` jobs. Preempt jobs `174491` and `174492` were not touched. Stage-2 was not launched.
- Local copies: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_s2_smoke10/`. This holds `run_summary.json`, `metrics.jsonl`, `TRAIN_COMPLETE`, `sacct.txt`, `job_177306.{out,err}`, the output bundle's JSON files, the `safetensors` header and the input bundle's `model_config.json`/`manifest.json`.

## 1. Slurm
- `sacct`: `COMPLETED 0:0`. Elapsed `00:13:17`; the trainer reports `elapsed_s=521.5`.
- Node: `orchard-community-3`, 4x H100 80GB HBM3.
- `MaxRSS`: `216135096K`, which is **206.1 GiB of 512 GiB** (40%).
- Timeline: PENDING from 18:27Z, running at 18:28Z, completed at about 18:41Z.

## 2. Live-log mirror
- `gs://cmu-gpucloud-jjyeung/orchard_live_logs/nav_s2_v11_smoke10_r1/job_177306.out` is present: 21 lines while running, plus the full `TRAIN_COMPLETE` and upload lines after the final flush.
- `.../job_177306.err` is present. It holds no `FATAL`, `Traceback` or `Error` lines, only gcloud copy progress, DA3 `OmegaConf` deprecation warnings and Python 3.10 notices.

## 3. Staging, preflight, scene exclusion, recovery mix
- The Carbon P0-1 DA3 tars were staged from `stage2_data_v1/da3_src.tar.zst` and `da3_deps.tar.zst`.
- Preflight printed `PREFLIGHT_OK da3+addict .../Depth-Anything-3-3d835ec1.../src/depth_anything_3/cfg.py transformers 5.3.0`.
- `EXCLUDE_SCENES`: `excluded_scenes` lists all 5 scenes (`1LXtFkjw3qL, 5q7pvUzZiYa, 7y3sRwLe3Va, VFuaQ6m2Qom, VLzqgDo317F`). After exclusion the dataset has `dataset_samples=59111` and `dataset_scenes=56`.
- `r2rce_train_10pct_s0` main buckets: stop 998, forward 37203, turn_left 10048, turn_right 9660.
- `r2rce_wall_recovery_v3` buckets (`recovery_mix_frac=0.18`): stop 0, forward 289, turn_left 441, turn_right 472.
- Balanced quota: `1/3/2/2`. Every step's `gt_counts` is `[2,6,4,4]`.

## 4. Training (10/10 steps)
- `nonfinite_steps=0`; all 10 steps were finite.
- Sharding: FSDP2, `world_size=4`, global batch 64. The model has 10.83B parameters, 6.45B of them trainable.
- Loss: 2.037 at step 1, 2.236 at step 2, 1.555 at step 4, 1.412 at step 10. The last-quarter mean is 1.391.
- `grad_norm` fell from 53.6 to 6.8. The LR followed 3 warmup steps, then cosine decay.
- `sec/step`: step 1 took 44.7 s (warm-up and compile). Steps 2–10 averaged **10.58 s** (range 9.0–15.5). The mean over all 10 steps was 13.99 s.
- Peak GPU memory: **45.45 GiB of 80 GiB**. The weights take 10.09 GiB.
- `gated_deltanet_fp32_count=72`, which matches `dtype_manifest.json`.
- Rotary `inv_freq` buffers are `torch.float32` in the dtype manifest: `visual.rotary_pos_emb`, `language_model.rotary_emb` and its `original_inv_freq`.
- `da3_metric_exported=False`:
  - The input bundle's `model_config.json` and `manifest.json` both say `"da3_metric_exported": false`.
  - The output bundle has **0 tensors with "metric" in the name** among its 2300 tensors. Its DA3 weights are only `frontend.trunk`, `depth_head` and `pose_head`.
- ETA for 2,500 steps: about **7.4 h** at the 10.58 s steady rate (2500 × 10.58 s = 26,450 s), plus about 10 min for startup and upload. The upper bound is 9.7 h at the 13.99 s all-steps mean. Both fit the launcher's default 1-day limit.

## 5. Cold reload and GCS upload
- `cold_reload_receipt.passed=true`, with `verified_fp32_count=72` and `nav_head_trained=true`.
- Logits, stop and polar max absolute differences are all `0.0` (tolerance `1e-5`). The reference and reloaded logits match: `[-2.171875, -1.0625, -1.2890625, -1.328125]`.
- Upload: `GCS_UPLOAD_START` at 18:41:02Z, then `GCS_UPLOAD_DONE ... (verified 7/7 bundle files)` at 18:41:44Z. That message comes after the launcher's fail-closed checks: `TRAIN_COMPLETE` must exist, each object must pass `ls`, and the remote file count must be at least the local count.
- `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_s2_v11_smoke10_r1/` holds `TRAIN_COMPLETE` (`ok`), `run_summary.json`, `metrics.jsonl` (10 rows) and `final_bundle/`.
- `final_bundle/` has 7 files: `model_consolidated.safetensors` (43,320,517,120 B, matching `bundle_bytes`), `model_config.json`, `dtype_manifest.json`, `nav_bridge_config.json` and 3 tokenizer files.
- `bundle_sha256` (reported by the trainer): `663e466c88fe230eb4cd667e746631b8ce37bdccdda4d0a0b890c6529180a3b1`.

## Observations (non-blocking)
1. **`freeze_qwen_vision=true`** shows in `train_start`, `TRAIN_COMPLETE` and `nav_bridge_config.json`, but the launcher ran with `FREEZE_QWEN_VISION=0` and passed no `--freeze-qwen-vision` flag. The trainer or bridge turns the freeze on by default for `spatial_v2` bundles. If the 2,500-step run should train the Qwen vision tower, confirm this default before launch.
2. **Export dtype:** the `safetensors` header shows all 2300 tensors as `F32`; 43.3 GB / 10.83B parameters is about 4 B per parameter. Meanwhile `cold_reload_receipt.export_dtype` reads `torch.bfloat16`. That field most likely names the parity compute dtype, not the storage dtype. The output bundle's `model_config.json` also has no explicit `da3_metric_exported` key, so downstream checks that require the key (rather than treating a missing key as False) would need it added.
3. The first watcher took a single empty `squeue` reply as "job gone". The job was unaffected. The replacement watcher, `scripts/watch_nav_s2_177306_v2.sh`, keys on `sacct` state instead.
