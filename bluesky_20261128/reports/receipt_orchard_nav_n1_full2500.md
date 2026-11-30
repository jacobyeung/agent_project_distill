# Receipt: N1 full 2,500-step R2R-CE navigation run on Orchard (job 177539)

**Verdict: PASS.** N1 (initialized from `m544`, staged as `backbone_N1`) trained 2,500 finite steps under FSDP2 on 4x H100. Its exported bundle reloaded cold with zero difference, and the job uploaded the bundle to GCS. Its training curve matches N0 within single-batch noise; the last-quarter loss is 0.241 for N1 and 0.242 for N0.

## 1. Slurm
| Field | Value |
|---|---|
| Job | 177539 (`a15_nav_n1_2500`, `advanced`, `--time=14:00:00`), submitted 2026-11-30T04:30:25Z, started 04:33:06Z |
| `sacct` | `COMPLETED 0:0` (job, `.batch` and `.extern`) |
| Elapsed | 03:35:05; trainer `elapsed_s` = 12,803 s |
| Batch `MaxRSS` | 192,278,260K = 183.4 GiB of 512 GiB |
| Node | `orchard-community-1` |
| Code tar | `nav_e2e_code_v3_fsdp2.tar.zst` sha256 `f123fac9…`. Compared with N0's tar, only the eval files changed; `train_nav_vla.py`, `orchard_train_nav_vla.sh`, `nav_policy.py` and `nav_dataset.py` are byte-identical (see `../logs/nav_n1_full2500_submit.txt`). |

## 2. Training
- **Steps:** 2,500/2,500 rows in `metrics.jsonl`; `nonfinite_steps=0` (my recount from `metrics.jsonl` also finds 0).
- **Loss at selected steps, N1 beside N0:**

  | Step | 1 | 100 | 500 | 1000 | 1500 | 2000 | 2500 |
  |---|---|---|---|---|---|---|---|
  | N1 loss | 2.027 | 1.130 | 0.542 | 0.572 | 0.267 | 0.836 | 0.078 |
  | N0 loss | 2.211 | 1.009 | 0.682 | 0.645 | 0.289 | 0.992 | 0.189 |

  Each value comes from a single batch, so the quarter means below are the fair comparison.
- **Quarter means (loss / action / polar / train accuracy):**

  | Steps | N1 | N0 |
  |---|---|---|
  | 1–625 | 0.952 / 0.920 / 0.129 / 0.649 | 0.963 / 0.931 / 0.128 / 0.633 |
  | 626–1250 | 0.656 / 0.635 / 0.085 / 0.764 | 0.652 / 0.631 / 0.086 / 0.765 |
  | 1251–1875 | 0.417 / 0.402 / 0.061 / 0.860 | 0.408 / 0.392 / 0.065 / 0.864 |
  | 1876–2500 | 0.241 / 0.229 / 0.048 / 0.928 | 0.242 / 0.230 / 0.049 / 0.926 |

- **Last-quarter window confusion (10,000 samples; ground truth stop/forward/left/right = 1,250/3,750/2,500/2,500):**

  | Class | N1 recall / precision / F1 (pred count) | N0 recall / precision / F1 (pred count) |
  |---|---|---|
  | stop | 0.998 / 0.993 / 0.995 (1,256) | 0.997 / 0.994 / 0.995 (1,254) |
  | forward | 0.921 / 0.898 / 0.910 (3,845) | 0.912 / 0.903 / 0.907 (3,787) |
  | turn_left | 0.908 / 0.931 / 0.920 (2,439) | 0.918 / 0.925 / 0.921 (2,481) |
  | turn_right | 0.924 / 0.939 / 0.931 (2,460) | 0.922 / 0.931 / 0.927 (2,478) |
  | overall | acc 0.928, macro-recall 0.938, macro-F1 0.939 | acc 0.927, macro-recall 0.937, macro-F1 0.938 |

  N1 predicts forward slightly more often than N0 (3,845 against 3,787) and predicts turns slightly less often.
- **Speed:** median 4.90 s/step and mean 5.00 s/step (N0: 4.77 and 4.88).
- **Peak VRAM per rank:** 35.50 GiB, flat from step 2 to the end (identical to N0); the weights take 8.77 GiB.

## 3. Configuration (from `run_summary.json` and the `train_start` event)
- Excluded scenes: all 5 (`1LXtFkjw3qL, 5q7pvUzZiYa, 7y3sRwLe3Va, VFuaQ6m2Qom, VLzqgDo317F`); `dataset_samples=59111` and `dataset_scenes=56`.
- FP32 GDN: 72/72 at train start (`gated_deltanet_fp32_count=72`) and again at cold reload (`verified_fp32_count=72`).
- `proprio_mode=none`, balanced quota stop/forward/left/right = 1/3/2/2, and `recovery_mix_frac=0.18` with `r2rce_wall_recovery_v3`. The bucket sizes match N0 exactly.
- Seed 17; global batch 64 (4 ranks × batch 4 × grad-accum 4); LM learning rate 1.5e-5, head learning rate 2e-4; history mode `hybrid_4g4r`; 9,419,800,311 total parameters, of which 6,672,787,063 are trainable. Apart from `arm` and `init_ckpt`, every field in `run_summary.json` matches N0.

## 4. Cold reload and bundle
- Offline cold reload: `passed=true`; `logits_max_abs_diff=0.0` and `polar_max_abs_diff=0.0`; exported as bf16 (reference logits `[-12.44, -0.39, -1.64, -2.05]`).
- Bundle: `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N1_10pct_s17_k2500/final_bundle/`
  - `policy_weights.safetensors`: 18,839,710,134 bytes; GCS crc32c `oECTtw==`. This is a composite upload, so GCS stores no md5.
  - The job computed `bundle_sha256` = `be0d8cf8054816565074e62af6aeaf2e2487e7e894a03237ed5b79080a13c77d` on the node. It differs from N0's (`5648d001…`), as it should. I did not download the 17.6 GiB file to recompute it.
  - The bundle also has `nav_policy_config.json` (`arm_name=N1`, `proprio_mode=none`), `dtype_manifest.json`, `lm_config/config.json` and `tokenizer/`.
- GCS prefix: 10 objects, 18,860,352,052 bytes (17.57 GiB), including `TRAIN_COMPLETE` (`ok`), `run_summary.json` and `metrics.jsonl`. `GCS_UPLOAD_DONE` was logged at 08:08:01Z.

## 5. Log checks
- `job_177539.out` has no Traceback, FATAL, REFUSED or NaN markers.
- `job_177539.err` has 30 pairs of Slurm `_cgroup_procs_check ... task_special/cgroup.procs: No such file or directory` messages, timed from 02:55 to 03:08 node-local time (the last ~13 minutes, during export and upload). These come from slurmstepd cgroup accounting, not from the trainer. N0's log has none. They did not affect the job: it exited `0:0` and the upload finished.
- Writes to `/project` or `/home`: none. The only `/project` path in the logs is the Python interpreter, which is read-only. All outputs went to `/tmp/a15_nav_177539/` and GCS.

## Local copies
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_n1_full2500/`: `run_summary.json`, `metrics.jsonl`, `TRAIN_COMPLETE`, `nav_policy_config.json`, `job_177539.{out,err}` (final GCS live-log mirror), `live.{out,err}`, `poll.log`. The job ID is in `../nav_n1_full2500_submit.txt`.

## Constraints kept
This lane only monitored the job: it submitted nothing and made no retries. I did not touch 174491 or 174492 and did not launch Stage-2. I made no writes to Orchard `/project` or `/home`, no code edits, no deletions and no Git operations, and I used only `gcloud_orchard.sh` for GCS.
