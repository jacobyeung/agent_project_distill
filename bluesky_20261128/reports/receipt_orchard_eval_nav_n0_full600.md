# Receipt: Orchard closed-loop Habitat eval, N0 k2500, `val_unseen_600_s0`

- **Job:** Orchard `177638` (`a15_nav_n0_ev600`, advanced partition, 4x H100, `orchard-community-1`). Submitted once at 2026-11-30T08:33:44Z; ran 08:36:51Z to 09:23:43Z. Final state `COMPLETED 0:0`, elapsed 00:46:52, `MaxRSS` 75,550,652 KB (72.1 GiB) of 512G. No retries. `174491`/`174492` untouched; Stage-2 not launched.
- **Bundle:** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_10pct_s17_k2500/final_bundle` (arm N0, qwen35, bf16, 72 fp32 tensors verified, 18,859,718,314 bytes). Code tar sha256 `65c68ca60769977f4329cdfc795aaa4df7fe2460ff72af88ecb0a115d88554a4` verified.
- **Config:** `EVAL_WORKERS=4`, `MAX_EPISODES=0`, max_steps 200, image 256, hfov 90, temperature 0, min_stop_steps 0, history 8 frames.

## Coverage
- 600/600 episodes merged, 600 unique IDs, `duplicates=0`, 11/11 scenes. Each worker processed 150 episodes and exited `rc=0`.
- Split manifest sha256 `f164d97d…b9dd9`; ordered ID sha256 `4f0afea7…b2042`.

## Metrics (scene-clustered bootstrap 95% CI, 11 scenes)
| Metric | Mean | 95% CI |
|---|---|---|
| SR | 0.0033 | [0.0000, 0.0114] |
| SPL | 0.0020 | [0.0000, 0.0070] |
| OSR | 0.3633 | [0.3183, 0.4066] |
| NE (m) | 8.089 | [6.854, 9.599] |
| nDTW | 0.0307 | [0.0224, 0.0403] |
| SDTW | 0.00055 | [0.0000, 0.0018] |
| collision_rate (mean per episode) | 0.0507 | [0.0275, 0.0800] |

TL is 16.75 m and mean steps are 199.35. Collisions occur on 7.69% of forward steps (micro rate; 3,311 of 43,075).

## Action distribution (119,611 steps)
STOP 7 (0.006%), FORWARD 43,075 (36.0%), LEFT 40,687 (34.0%), RIGHT 35,842 (30.0%). Only 7 of 600 episodes stop (stop_rate 0.0117); the median per-episode maximum stop probability is 0.00067.
**Finding:** N0 passes within the success radius in 36% of episodes (OSR) but almost never emits STOP, so its SR is near zero. The near-zero SR therefore comes from STOP calibration, not from failing to reach the goal.

## Latency (batch 1, H100, bf16)
Policy: p50 56.88 ms, p95 61.78 ms, mean 57.84 ms. End-to-end step (policy plus Mesa render): p50 67.20 ms, p95 83.90 ms. These cover 119,611 timed steps. Model load takes 119–149 s per worker; peak VRAM is 43.79 GiB per worker.

## Mesa and stub telemetry
`HABITAT_GPU_MODE=mesa`, `LIBGL_ALWAYS_SOFTWARE=1`, shipped Mesa llvmpipe 26.3.1 (sha256 `be6f6f8f…`), `LP_NUM_THREADS=8`, `habitat_numba=0.0.0+mesa_cpu_stub`, EGL probe OK (gpu_device_id=-1), `blank_frames_seen=0`. The only stderr warning is the expected notice that rendering uses Mesa EGL rather than a CUDA GPU. Stderr contains no tracebacks or FATAL lines.

## Artifacts
- GCS: `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/evalhab_N0_k2500_val_unseen_600_s0/`, 26 objects, 2.60 MiB. The launcher reported `GCS_UPLOAD_DONE` and verified `summary.json`, `episodes.jsonl`, `eval_meta.json` and `EVAL_COMPLETE`.
- Local copies: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_n0_full600/{summary.json,episodes.jsonl,eval_meta.json,job_177638.out,job_177638.err}`. I recomputed the episode count, unique IDs, scenes, action counts, SR and OSR from `episodes.jsonl`; all match `summary.json`.
- Submit record: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_n0_full600_submit.txt`. Watch log: `.../logs/evalhab_n0_full600_watch.log`.
