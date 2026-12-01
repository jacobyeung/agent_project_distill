# Receipt: Orchard Stage-2 `s2_v12_lm` (job `178405`), ACCEPTED

Written 2026-12-01 ~14:00 ET by lane `spatial_v2_v11/s3_v12b_launch` (trinity-2-18).
- **Small files:** `logs/s2_v12_lm/`: `run_summary.json`, `train_log.jsonl`, `config_summary.json`, `cold_reload_receipt.json`, `consolidated_bundle/{dtype_manifest.json, model_config.json, model_consolidated.safetensors.sha256}`, `gcs_listing.txt`, `weights_object.txt`, `sacct.txt`, and the live-log snapshots `job_178405.{out,err}.snapshot`.
- **Check:** `stage/s3_v12b_launch/accept_bundle.sh s2 …`, output in `stage/s3_v12b_launch/accept_s2_v12_lm.out`: 14/14 PASS, `ACCEPT_PASS`. The same script gave ACCEPT_PASS on last night's Stage-3 178221. On last night's Stage-2 177941 it passed every check except the join line, as it should: that check expects this run's 7,289 rows on 202 captures, and 177941 had 5,476 on 213.
- **No weights were downloaded. The checkpoint was not evaluated in any way:** no QA, no R0-dev, no benchmark run.

## Verdict
ACCEPTED. `EXPECTED_S2_BUNDLE_SHA256` for Stage-3 is **`4311adb481b5d8b7a870ac8a79cd708b638565901e537c7fe4ff79234cf5c17e`**. Stage-3 job `178629` was submitted with it at 2026-12-01 13:57:28 ET (`logs/s3_v12b_cov_submit.txt`).

## 1. Slurm
- `sacct`: **COMPLETED 0:0**, elapsed **05:41:52**, from 08:14:31 to 13:56:23 Orchard local time, on `orchard-community-2`. The run used 4x H100 80GB with FSDP2.
- Batch `MaxRSS` was **336,087,400 K = 320.5 GiB of 512 GiB**. This is cgroup accounting, and it includes file cache from the 250-step saves and the export. Rank-0 host+child RSS stayed at 5.2–5.4 GiB.

## 2. Training
- 1,000 of 1,000 steps (`train_log.jsonl` steps 1–1000, `run_summary.steps=1000`), with every logged number finite.
- Mean step time was 19.63 s. Peak VRAM was **54.20 GiB allocated / 70.85 GiB reserved** (rank 0), with weights 10.08 GiB and activations up to 38.91 GiB. These equal 177941's figures.

| step | total | lm | geo | qmg | zhi | grad_norm |
|---|---|---|---|---|---|---|
| 1 | 9.738 | 1.935 | 4.111 | 6.189 | 0.161 | 64.66 |
| 250 | 3.384 | 0.241 | 0.213 | 5.421 | 0.114 | 9.16 |
| 500 | 2.562 | 0.229 | 0.209 | 3.767 | 0.119 | 7.47 |
| 750 | 2.046 | 0.171 | -0.115 | 3.597 | 0.121 | 5.24 |
| 1000 | 1.759 | 0.183 | -0.136 | 3.031 | 0.136 | 6.15 |

- **50-step window means of the total loss:**

| Steps | This run | 177941 |
|---|---:|---:|
| 1–50 | 6.28 | 6.35 |
| 226–275 | 2.62 | 2.63 |
| 476–525 | 2.14 | 2.17 |
| 726–775 | 1.82 | 1.85 |
| 951–1000 | 1.74 | 1.73 |

- **Memory, rank 0** (host / child / cgroup, GiB):

| Step | Host RSS | Child RSS | Cgroup |
|---:|---:|---:|---:|
| 1 | 3.52 | 1.73 | 86.1 |
| 250 | 3.56 | 1.75 | 86.1 |
| 500 | 3.67 | 1.69 | 123.7 |
| 750 | 3.66 | 1.69 | 160.3 |
| 1000 | 3.66 | 1.75 | 201.7 |

  The cgroup figure rises about 41 GiB at each save, which is file cache. Process memory stayed flat.

## 3. Data at start-up
- The job staged `gs://…/stage2_data_v1/e05_v3n_r2_s2_nodt.jsonl` (`Staging E05 traces …`). Its rows hash is `42678fed…4792`; see `logs/s2_v12_lm_submit.txt`.
- Join receipt: **`e05_matched_rows=7289`, `e05_matched_captures=202`**, `k1_captures=233`. This matches the CPU probe 178404.

## 4. Export, cold reload, upload
- **Bundle files.** `gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v12_lm/consolidated_bundle/` holds:
  - `model_consolidated.safetensors`: **43,278,447,980 B**, generation `1796151377566851`, written 18:56:17Z;
  - the `.sha256` sidecar, `dtype_manifest.json`, `model_config.json` and `tokenizer/`.
- **Receipts.** `run_summary.json`, `train_log.jsonl`, `config_summary.json` and `cold_reload_receipt.json` sit under `s2_v12_lm/`.
- **Completion.** The job log reads `Verified GCS upload (43278447980 bytes)` and then `Spatial-V2 Stage-2 complete. Verified bundle & receipts synced to gs://…/s2_v12_lm` at 18:56:20Z. The GCS object size equals the launcher-verified size.
  - No separate completion-marker object exists. 177941 had none either. The completion line is the marker.
  - `manifest.json` and `live_state_digest.json` are absent. Only Stage-3 writes them.
- **Weights SHA-256.** `4311adb4…c17e` agrees across four sources: `dtype_manifest.json` `weights_sha256`, the `.sha256` sidecar, `cold_reload_receipt.json` and `run_summary.json` `consolidated_bundle.weights_sha256`.
- **Tensors.** `dtype_manifest.json` lists 2,238 tensors and **72/72 FP32 GatedDeltaNet tensors**. The cold reload also counts 72. The manifest names no `da3_metric` tensor.
- **Cold reload** (offline): **PASS**. `logits_max_abs_diff=0.0664` (177941: 0.0625; bf16 tolerance 0.15). `z_final_max_abs_diff=0.0`. The tokenizer loaded offline.
- **Frozen base vision.**
  - `base_vision_trainable_params=0` at step 0 and at the end.
  - `base_vision_sha256` `f8f79e0e…87ed` is the same at both points (`match=true`).
  - The vision LoRA-B max went from 0 to 6.03e-4, so the LoRA trained.

## Items not checked
Nothing in the acceptance list was left unchecked.
