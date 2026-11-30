# Receipt: N0 full 2,500-step R2R-CE navigation run on Orchard (job 177444)

**Verdict: PASS.** N0 (initialized from B0, `Qwen3.5-9B@c2022362`) trained 2,500 finite steps under FSDP2 on 4x H100. Its exported bundle reloaded cold with zero difference, and the job uploaded the bundle to GCS.

## 1. Slurm
| Field | Value |
|---|---|
| Job | 177444 (`a15_nav_n0_2500`, `advanced`, `--time=14:00:00`), submitted 2026-11-30T00:44:33Z |
| `sacct` | `COMPLETED 0:0` (job, `.batch` and `.extern`) |
| Elapsed | 03:29:40; trainer `elapsed_s` = 12,488 s |
| Batch `MaxRSS` | 173,832,320K = 165.8 GiB of 512 GiB |
| Node | `orchard-community-1` |

## 2. Training
- **Steps:** 2,500/2,500 rows in `metrics.jsonl`; `nonfinite_steps=0` (my recount from `metrics.jsonl` also finds 0).
- **Loss at selected steps:**

  | Step | 1 | 100 | 500 | 1000 | 1500 | 2000 | 2500 |
  |---|---|---|---|---|---|---|---|
  | Loss | 2.211 | 1.009 | 0.682 | 0.645 | 0.289 | 0.992 | 0.189 |

  Each value comes from a single batch, so it varies widely from step to step. The mean loss over the last quarter is 0.242 (action 0.230, polar 0.049). Training accuracy over the last quarter is 0.927 and macro-F1 is 0.938, with stop recall at 0.997.
- **Speed:** median 4.77 s/step and mean 4.88 s/step over all 2,500 steps.
- **Peak VRAM per rank:** 35.50 GiB, flat from step 2 to the end; the weights take 8.77 GiB.

## 3. Configuration (from `run_summary.json`)
- Excluded scenes: all 5 (`1LXtFkjw3qL, 5q7pvUzZiYa, 7y3sRwLe3Va, VFuaQ6m2Qom, VLzqgDo317F`); 59,111 samples and 56 scenes remain (from the `train_start` event).
- FP32 GDN: 72/72 at train start (`gated_deltanet_fp32_count=72`) and again at cold reload (`verified_fp32_count=72`).
- `proprio_mode=none`, balanced quota stop/forward/left/right = 1/3/2/2, and `recovery_mix_frac=0.18` with `r2rce_wall_recovery_v3`.
- Seed 17; global batch 64 (4 ranks × batch 4 × grad-accum 4); LM learning rate 1.5e-5, head learning rate 2e-4, 125 warmup steps; history mode `hybrid_4g4r`.

## 4. Cold reload and bundle
- Offline cold reload: `passed=true`; `logits_max_abs_diff=0.0` and `polar_max_abs_diff=0.0`; exported as bf16.
- Bundle: `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_10pct_s17_k2500/final_bundle/`
  - `policy_weights.safetensors`: 18,839,710,134 bytes; GCS crc32c `twxGFA==`.
  - The job computed `bundle_sha256` = `5648d001cff16c38980453e5983fa9bb466d1aa5eb2e2f4373c9fe385313eb24` on the node. I did not download the 17.6 GiB file to recompute it.
  - The bundle has `nav_policy_config.json`, not the `policy_config.json` named in the brief. This file name also appeared in the smoke bundle. The bundle also has `dtype_manifest.json`, `lm_config/config.json` and `tokenizer/`.
- GCS prefix: 10 objects, 18,860,352,028 bytes (17.57 GiB), including `TRAIN_COMPLETE`, `run_summary.json` and `metrics.jsonl`.

## Local copies
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n0_full2500/`: `run_summary.json`, `metrics.jsonl`, `TRAIN_COMPLETE`, `job_177444.{out,err}` (GCS live-log mirror), `poll.log`, `poll.sh`. The job ID is in `../nav_n0_full2500_submit.txt`.

## Constraints kept
I submitted once and made no retries. I did not touch 174491 or 174492 and did not launch Stage-2. I made no writes to Orchard `/project` or `/home`, no code edits, no deletions and no Git operations, and I used only `gcloud_orchard.sh` for GCS.
