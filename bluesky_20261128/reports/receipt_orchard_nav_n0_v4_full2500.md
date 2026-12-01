# Receipt: Orchard job 177944, N0_v4 (Qwen3.5-9B, R2R-CE, recipe v4, 2,500 steps)

Lane `spatial_v2_v11/orchard_nav_n0_v4_accept`. Open-loop numbers only; no closed-loop claim. Local copies: `logs/nav_n0_v4_full2500/`.

GCS prefix: `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v4_10pct_s17_k2500/`

## Run facts
- sacct: COMPLETED 0:0, elapsed 07:12:48. Training elapsed_s 25,826 (mean_step_s 9.599), so 5.81 steps/min overall (watchdog spm 6.32 during training steps).
- Steps: 2,500 of 2,500 (`run_summary.json` status TRAIN_COMPLETE, `nonfinite_steps` 0). `metrics.jsonl`: 2,514 rows, 0 non-finite floats; first loss 2.616, final 0.389, last-quarter mean 0.426 (action 0.409, rem_dist 0.0121, polar 0.0443).
- Watchdog: peak VRAM 35.5 GiB (summary 35.502), max RSS 164.3 GiB.
- Recipe: NAV_RECIPE v4; 72 of 72 FP32 GDN tensors (cold reload verified 72); 59,111 samples; 56 scenes, 5 excluded (1LXtFkjw3qL, 5q7pvUzZiYa, 7y3sRwLe3Va, VFuaQ6m2Qom, VLzqgDo317F); 5,701 soft-stop frames; quota stop:forward:left:right = 1,9,3,3 (stop bucket soft_stop_target, radius 1.0 m); num_workers 0; FSDP2, world size 4, global batch 64, seed 17; lm_lr 1.5e-5, head_lr 2e-4; rem_dist weight 0.5, label smoothing 0.05; recovery mix 0.18.
- Cold-reload parity: passed; max abs diff 0.0 for logits, polar, stop, move and rem_dist; export dtype bfloat16.
- Final-bundle hash (summary): sha256 `ffd036692bdc2f5d09f58172d6e2a5d79535e9fd7918267f143eceb018b1da57`, 18,839,973,728 bytes.

## Validation history (train_cal_dev held-out, 4,840 samples, 84 terminal-stop, 463 within-1m)
| step | terminal-stop AUROC | within-1m stop AUROC | rem-dist MAE (m) | move3 acc | composite | is_best |
|---|---|---|---|---|---|---|
| 250 | 0.8820 | 0.8977 | 2.0974 | 0.7307 | 0.7841 | yes |
| 500 | 0.8875 | 0.9053 | 2.2045 | 0.7359 | 0.7853 | yes |
| 750 | 0.8853 | 0.9006 | 2.0449 | 0.7477 | 0.7928 | yes |
| 1000 | 0.8931 | 0.9194 | 2.0515 | 0.7096 | 0.7905 | no |
| 1250 | 0.9015 | 0.9214 | 1.9518 | 0.7565 | 0.8096 | yes (best) |
| 1500 | 0.8987 | 0.9086 | 1.9295 | 0.7323 | 0.7968 | no |
| 1750 | 0.8990 | 0.9233 | 1.8989 | 0.7412 | 0.8081 | no |
| 2000 | 0.8903 | 0.9040 | 1.8887 | 0.7363 | 0.7973 | no |
| 2250 | 0.8967 | 0.9159 | 1.8580 | 0.7447 | 0.8070 | no |
| 2500 | 0.8719 | 0.8818 | 1.8581 | 0.7401 | 0.7886 | no |

All validations finite. `best_val_step` = 1250 (composite 0.8096). Final step 2500 composite 0.7886.
Training per-class (last quarter, 10,000 samples): overall acc 0.888, stop recall 0.974, stop precision 0.186.

## Bundles on GCS
| path | contents | weights size (listing) |
|---|---|---|
| `TRAIN_COMPLETE` (top level) | content `ok`, 3 bytes | n/a |
| `best_bundle/` | BEST_BUNDLE_READY.json, best_val.json, dtype_manifest.json, nav_policy_config.json, policy_weights.safetensors, lm_config/, tokenizer/ | 18,839,973,728 |
| `final_bundle/` | dtype_manifest.json, nav_policy_config.json, policy_weights.safetensors, lm_config/, tokenizer/ | 18,839,973,728 |

- Best bundle READY: step 1250, weights sha256 `7bf83fe6458b7e542e0155075b8049f25c57f746b81fcc25aa1e1ef6d39af0cb`, weights_bytes 18,839,973,728 (equals the GCS object size), 8 files, composite 0.8096.
- `best_bundle_pointer.json`: step 1250, attempt_uid 5b316adea2d1, same weights sha256, status READY; agrees with the best-bundle READY. The best-bundle weights sha256 and bytes also equal the step-1250 snapshot READY, so `best_bundle/` is the step-1250 snapshot.
- `final_bundle/` has no READY file and no `TRAIN_COMPLETE` inside it; its only hash record is `run_summary.json` `bundle_sha256` (above), which I did not recompute (no weights downloaded). Its object size equals the best bundle's size.

## Snapshots (`best_snapshots/`, each with READY)
| step | dir | weights sha256 | composite |
|---|---|---|---|
| 250 | step_250_8816ce6027b6 | 1239a6561de2e9b04e41016591147059f9253b836b5d0e73ca68fbfd89e463ba | 0.7841 |
| 500 | step_500_db7a2de612d2 | 118a54423ae8148a64653220db2d49ab7a71fe57e617243979701ca17ed87694 | 0.7853 |
| 750 | step_750_68b1fcb91afb | a3998c2dda3e7fa373b1d9df53d64de7998cd195897f7aada3aa867ff0143fd8 | 0.7928 |
| 1250 | step_1250_5b316adea2d1 | 7bf83fe6458b7e542e0155075b8049f25c57f746b81fcc25aa1e1ef6d39af0cb | 0.8096 |

All weights objects are 18,839,973,728 bytes. Step 250 sync: snapshot_ok and pointer_ok true.

## Acceptance
- Passed: 2,500/2,500 steps; finite losses and validations; best and final bundles present with weights; best READY, pointer and snapshot hashes agree; size matches; 72/72 FP32; recipe counts; cold-reload parity 0.0; peak VRAM under 50 GiB; RSS under 250 GiB.
- Not checkable here: final_bundle weights hash against GCS (no READY file; no weights downloaded); `TRAIN_COMPLETE` exists only at the top level, not inside either bundle (the brief's "both bundles plus TRAIN_COMPLETE" is met by the top-level marker).
- Not downloaded by design: all weights. `final_bundle/nav_policy_config.json` also not downloaded (not on the task's list); best_bundle config is identical in size (1,036 bytes) and in recorded sha256 across snapshots.

## Closed-loop status
The step-750 snapshot scored 1 of 84 on the held-out training scenes (`reports/receipt_diag_nav_n0_v4_midrun_caldev.md`). The final bundle has not been evaluated closed-loop yet. A diagnosis is in progress (`reports/debug_nav_v4_closed_loop.md`).
