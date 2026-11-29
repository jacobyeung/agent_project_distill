# Receipt: N0 20-step FSDP2 smoke r2 on Orchard `advanced` (2026-11-29)

**Verdict: PASS.** Job **177192** (`a15_cot_apnav0s3`) ran 20 finite steps, exported the bundle, passed cold-reload parity exactly and uploaded to GCS. `sacct`: `COMPLETED 0:0`, elapsed 14:24, batch `MaxRSS=188,439,604K` (~180 GiB of 512 GiB).

## Code fix (`work_nav_e2e_vla/nav_policy.py` only)
- `_run_lm_taps` now calls `_create_causal_mask_compat(..., cache_position=pos_1d)` and `_update_linear_attn_mask_compat(text_model, mask, pos_1d)`. Both dispatch on the live signature, using the same pattern as `spatial_v2/stage2_model.py`. The old `_update_linear_attn_mask(mask, None)` would have crashed next on 5.3 (`cache_position[0]`).
- Decoder layers receive `cache_position=pos_1d` when their `forward` accepts it, and a tuple return is unwrapped.
- `build_tiny_qwen35_config` passes `text_config.to_dict()` and `vision_config.to_dict()`. transformers 5.3 silently drops sub-config objects, which broke 10 tiny-model tests.
- `train_nav_vla.py` and `spatial_v2_nav_bridge.py` needed no change. Export and cold reload use `from_pretrained` configs, and FSDP2 uses `spatial_v2`'s compat helpers. `work_vla_libero_s2/` has no `create_causal_mask`, `_update_linear_attn_mask` or `cache_position` call sites (read-only check).

## Tests (trinity-2-28, CPU, `p1cpu` torch 2.11)
`test_nav_qwen35_fsdp2.py test_nav_s2_bridge.py test_nav_e2e.py`: **27/27 pass** on transformers 5.12.1 and **27/27 pass** on 5.3.0 (`/scratch/jjyeung/pydeps/tf530`). Torch 2.6 was not tested on CPU; Orchard's `e_sv` torch 2.6 run covers it.

## Code tarball
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_e2e_code_v3_fsdp2.tar.zst`, sha256 `7f0289140340cb29910dc7306dd7fccd1bf96b54d465d4faa6c8eb1dc080e137`. This matches the uploaded `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst`. The previous tarball is kept as `*.prev_r1`.

## Orchard blocker found and worked around
- `/project/community` is **100% full** (10T/10T, `Disk quota exceeded`), and our Orchard `/home` quota is also exhausted.
- Slurm could not create stdout files on `/project`, so 177188 (this lane's first submit) and the stale preempt smoke **177070** died at start with `RaisedSignal:53`. 177070 is therefore already gone; no `scancel` was needed. 174491 and 174492 were not touched.
- gcloud with `CLOUDSDK_CONFIG=/project/community/jjyeung/gcloud` fails because it cannot write `credentials.db`.
- Workaround (no launcher edit): `sbatch --wrap` copies the gcloud config to node `/tmp`, runs `/project/community/jjyeung/nav_v3_launch/orchard_train_nav_vla.sh N0 20 17`, and pushes the log to `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/smoke_logs/a15_cot_apnav0s3_177192.log` every minute. Local copy: `bluesky_20261128/logs/nav_n0_smoke_r2/job_177192.log`.
- The full run needs the same wrapper, or free space on `/project`.

## Criteria
| Check | Result |
|---|---|
| EXCLUDE_SCENES | all 5 filtered (`1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F`); 59,111 samples / 56 scenes |
| FP32 GDN | 72/72 at start, 72/72 after training, 72/72 verified at export cold reload |
| Steps | 20/20, `nonfinite_steps=0`; loss 2.211 → 1.423 |
| Peak VRAM/rank | 35.50 GiB (< 72 GiB); weights 8.77 GiB |
| sec/step | step 1 took 172 s (warmup); median of steps 2–20 is 5.8 s; mean 12.2 s, because 6 steps took 13–42 s |
| 2,500-step ETA | ~4.0 h at the median, ~8.5 h at the mean |
| Cold reload | `passed=true`, logits and polar `max_abs_diff = 0.0` |
| GCS | `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_10pct_s17_k20_j177192/`: 10 objects, 17.56 GiB (`final_bundle/`, `run_summary.json`, `metrics.jsonl`, `TRAIN_COMPLETE`); bundle sha256 `24931df6…57e66` |

The full 2,500-step N0 run was not launched; it waits for orchestrator instruction. No Git, no deletions, no `spatial_v2/` edits.
