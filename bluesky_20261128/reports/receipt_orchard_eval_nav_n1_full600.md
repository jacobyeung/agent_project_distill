# Receipt: Orchard closed-loop Habitat eval, N1 k2500, `val_unseen_600_s0`

- **Job:** Orchard `177644` (`a15_nav_n1_ev600`, advanced partition, 4x H100, `orchard-community-1`). I submitted it once, after a dry run, at 2026-11-30T09:28:13Z. It ran 09:30:54Z to 10:17:56Z and finished `COMPLETED 0:0` after 00:47:02. `MaxRSS` was 75,537,548 KB (72.0 GiB) of 512G. There were no retries. `174491` and `174492` stayed untouched (still PENDING in `preempt`), and Stage-2 was not launched.
- **Bundle:** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N1_10pct_s17_k2500/final_bundle` (`TRAIN_COMPLETE` present). The bundle is arm N1, qwen35, bf16, with 72 fp32 tensors verified on every worker. The launcher checked the bundle size at 18,859,718,314 bytes. The submit wrapper verified the code tar sha256 before extracting it.
- **Config (same as N0):** `EVAL_WORKERS=4`, `MAX_EPISODES=0`, max_steps 200, image 256, hfov 90, temperature 0, min_stop_steps 0, history 8 frames.

## Coverage
- All 600/600 episodes merged, with 600 unique IDs (`duplicates=0`) across 11/11 scenes. Each worker processed 150 episodes and exited `rc=0`.
- Split manifest sha256 is `f164d97d…b9dd9` and ordered-ID sha256 is `4f0afea7…b2042`. Both match N0.

## Metrics (scene-clustered bootstrap 95% CI, 11 scenes)
| Metric | N1 mean | N1 95% CI | N0 mean | Paired delta N1−N0 [95% CI] |
|---|---|---|---|---|
| SR | 0.0150 | [0.0082, 0.0196] | 0.0033 | **+0.0117 [+0.0019, +0.0188]** |
| SPL | 0.0090 | [0.0049, 0.0119] | 0.0020 | **+0.0071 [+0.0015, +0.0111]** |
| OSR | 0.4067 | [0.3282, 0.4743] | 0.3633 | +0.0433 [−0.0102, +0.0945] |
| NE (m) | 8.165 | [7.230, 9.305] | 8.089 | +0.076 [−0.481, +0.608] |
| nDTW | 0.0232 | [0.0145, 0.0360] | 0.0307 | −0.0075 [−0.0158, +0.0031] |
| SDTW | 0.00191 | [0.00072, 0.00305] | 0.00055 | **+0.00137 [+0.00032, +0.00230]** |
| collision_rate (mean per episode) | 0.0549 | [0.0272, 0.0946] | 0.0507 | +0.0042 [−0.0055, +0.0179] |

I computed the paired deltas over the 600 common episode IDs, resampling the 11 scenes with 10,000 bootstrap draws (seed 0). On SR, 9 episodes succeed only under N1 and 2 succeed only under N0. On OSR, 98 episodes reach the goal radius only under N1 and 72 only under N0. TL is 19.16 m (N0: 16.75 m) and mean steps are 194.34 (N0: 199.35). Collisions occur on 9.30% of forward steps (4,674 of 50,270; N0: 7.69%).

## Action distribution (116,606 steps)
- **Counts:** STOP 42 (0.036%), FORWARD 50,270 (43.1%), LEFT 24,624 (21.1%), RIGHT 41,670 (35.7%).
- **Stopping:** 42 of 600 episodes stop (stop_rate 0.070, against 0.0117 for N0). The median per-episode maximum stop probability is 0.00135.
- **Stops that land:** 18 of the 42 stopped episodes had come within the success radius during the episode, and 9 of the 42 succeed.

**Finding:** N1 beats N0 on SR, SPL and SDTW, and all three paired CIs exclude zero. The gain comes mostly from 6x more STOP emissions. N1 also moves forward more (43% of steps against 36%) and turns less evenly (LEFT 21%, RIGHT 36%). OSR, NE, nDTW and collision_rate do not differ significantly. SR stays low in absolute terms because STOP calibration still limits it: 244 episodes reach the goal radius but only 9 succeed.

## Latency (batch 1, H100, bf16)
- **Policy:** p50 57.10 ms, p95 62.23 ms, mean 58.17 ms.
- **End-to-end step (policy plus Mesa render):** p50 67.30 ms, p95 83.91 ms.
- **Coverage:** these figures cover all 116,606 timed steps.
- **Load and memory:** model load takes 118–149 s per worker, and peak VRAM is 43.79 GiB per worker.
- **Elapsed:** the slowest worker's eval loop ran 2,312 s.

## Mesa and stub telemetry
- **Rendering setup:** `HABITAT_GPU_MODE=mesa` with `LIBGL_ALWAYS_SOFTWARE=1`, `LP_NUM_THREADS=8` and `habitat_numba=0.0.0+mesa_cpu_stub`.
- **Shipped tarballs:** Mesa llvmpipe 26.3.1 (sha256 `be6f6f8f…`), the eval assets tar (`f9790a17…`) and the habitat env tar (`c3986b89…`) all passed sha256 checks.
- **Render checks:** the EGL probe returned `EGL_PROBE_OK gpu_device_id=-1` and `blank_frames_seen=0`.
- **Stderr:** the only warning is the expected notice that rendering uses Mesa EGL rather than a CUDA GPU. Stderr contains no tracebacks or FATAL lines.

## Artifacts
- **GCS:** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/evalhab_N1_k2500_val_unseen_600_s0/` holds 26 objects (2,674,082 bytes). The launcher reported `GCS_UPLOAD_DONE` and verified `summary.json`, `episodes.jsonl`, `eval_meta.json` and `EVAL_COMPLETE`.
- **Local copies:** `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_n1_full600/{summary.json,episodes.jsonl,eval_meta.json,job_177644.out,job_177644.err}`. I recomputed the episode count, unique IDs, scenes, action counts and every metric mean from `episodes.jsonl`; all match `summary.json`.
- **Analysis script:** `/scratch/jjyeung/orch_home_distill/bluesky_20261128/scripts/analyze_evalhab_n1_vs_n0.py`, which is read-only and computes the paired scene bootstrap.
- **Submit record:** `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_n1_full600_submit.txt` (raw output in `..._submit_raw.txt`).
- **Watch log:** `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_n1_full600_watch.log`.
