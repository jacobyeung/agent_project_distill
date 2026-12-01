# Receipt: Orchard Stage-2 `s2_v11_full1000` (job `177941`) — ACCEPTED

Written 2026-11-30 22:27 EST by lane `spatial_v2_v11/s2_accept_s3_submit_chain` (trinity-2-18). Small files in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s2_v11_full1000/` (`run_summary.json`, `bundle_manifest.json` = copy of `consolidated_bundle/dtype_manifest.json`, `train_log.jsonl`, `model_consolidated.safetensors.sha256`, `cold_reload_receipt.json`, `config_summary.json`, live-log snapshots `job_177941.{out,err}.snapshot`). Bundle weights were not downloaded.

## Verdict
ACCEPTED. `EXPECTED_S2_BUNDLE_SHA256` for Stage-3 = **`5529a5a3cf663e956210cb0927dbcc86b27595812e64df3537e83b9716f07385`**. Stage-3 job `178221` was submitted with it at 2026-11-30 22:24:27 EST.

## 1. Slurm
- `sacct`: **COMPLETED 0:0**, elapsed **05:36:12** (start 2026-11-30T16:47:47, end 22:23:59 Orchard local time), node `orchard-community-4`, 4x NVIDIA H100 80GB HBM3, FSDP2 world size 4.
- Batch `MaxRSS` **365,169,500 K = 348.3 GiB of 512 GiB**. This figure tracks the cgroup memory accounting (file cache from the 250-step checkpoint saves and the 43 GB export), not process memory: rank-0 host+child RSS stayed at 5.1–5.4 GiB for all 1,000 steps (max 5.42 GiB).

## 2. Training
- 1,000 steps, mean 19.17 s/step (live-log rate 20–22 s/step near the end). Peak VRAM 54.20 GiB allocated / 70.85 GiB reserved per rank (rank 0), weights 10.08 GiB, activations max 38.91 GiB.
- Loss curve (`train_log.jsonl`, single steps):

| step | total | lm | geo | qmg | zhi | grad_norm |
|---|---|---|---|---|---|---|
| 1 | 9.616 | 2.095 | 4.095 | 5.653 | 0.164 | 58.12 |
| 250 | 3.257 | 0.377 | 0.228 | 4.848 | 0.123 | 9.74 |
| 500 | 2.894 | 0.320 | 0.163 | 4.337 | 0.114 | 13.15 |
| 750 | 2.017 | 0.174 | -0.205 | 3.705 | 0.129 | 8.74 |
| 1000 | 1.592 | 0.136 | -0.059 | 2.651 | 0.134 | 8.94 |

  50-step window means: steps 1–50 6.35, 226–275 2.63, 476–525 2.17, 726–775 1.85, 951–1000 1.73.
- Memory accounting (cgroup, logged at the save step, before that step's save): step 250 105.0 GiB, step 500 146.7 GiB, step 750 188.0 GiB, step 1000 229.3 GiB, i.e. +41 GiB per 250-step save (file cache). Rank-0 host+child RSS at steps 1/100/150/200/500/1000: 5.15/5.17/5.15/5.17/5.28/5.28 GiB. Process memory stayed flat across all saves and the epoch rollovers.

## 3. Export, cold reload, upload
- Consolidated bundle: 2,238 tensors, 72/72 FP32 GatedDeltaNet tensors (`dtype_manifest.json` and cold reload), tokenizer saved and reloaded offline.
- `da3_metric_exported=false`: the exporter refuses any `da3_metric` key and the cold-reload loader refuses it again; both passed. No `da3_metric` names in the FP32 manifest.
- Offline cold reload (`HF_HUB_OFFLINE=1`): **PASS**, `logits_max_abs_diff=0.0625` (bf16 tolerance 0.15), `z_final_max_abs_diff=0.0`.
- Frozen base vision: `base_vision_trainable_params=0` at step 0 and at the end; `base_vision_sha256` `f8f79e0e67270d3d47afa7ddaa0b62d45676693cf4810738384da0c1c64987ed` at step 0 = end (`match=true`); vision LoRA-B max 5.93e-4 at the end (the LoRA trained).
- GCS: `gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/consolidated_bundle/model_consolidated.safetensors`, **43,278,447,980 B**, launcher size check passed at 03:23:56Z. Also `.sha256`, `dtype_manifest.json`, `model_config.json`, `tokenizer/`, plus `run_summary.json`, `train_log.jsonl`, `config_summary.json`, `cold_reload_receipt.json` under `s2_v11_final/`.
- Weights SHA-256 `5529a5a3cf663e956210cb0927dbcc86b27595812e64df3537e83b9716f07385` agrees across `dtype_manifest.json` `weights_sha256`, the `.sha256` sidecar, `cold_reload_receipt.json` and `run_summary.json` `consolidated_bundle.weights_sha256`.

## Notes
- The Stage-3 launcher compares `EXPECTED_S2_BUNDLE_SHA256` with `consolidated_bundle/dtype_manifest.json` `weights_sha256`, then requires the `.sha256` sidecar to match, then re-verifies the full digest in Python (`orchard_stage3_launch.sh` lines 299–309). The bundle has no `manifest.json`/`bundle_manifest.json`; `bundle_manifest.json` here is the `dtype_manifest.json` copy.
- The Stage-3 smoke `177244` ran unpinned (`ALLOW_UNPINNED_PARENT=1`), so job `178221` is the first pinned-parent Stage-3 run.
