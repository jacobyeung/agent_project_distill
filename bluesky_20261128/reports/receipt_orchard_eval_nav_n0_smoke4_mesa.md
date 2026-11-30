# Receipt: Orchard N0 k2500 Mesa Habitat eval smoke (4 episodes, 4× H100)

- Job `177637` (`a15_nav_evsm`), submitted once 2026-11-30 08:13Z after `ORCH_SUBMIT_DRY_RUN=1` confirmed `GCS_CODE_TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` (GCS `.sha256` = `65c68ca6...54a4`). Preflight: `TRAIN_COMPLETE`, `policy_weights.safetensors` (17.55 GiB), Mesa tar and code `.sha256` present; queue held only `174491`/`174492` (untouched).
- Run: `RUN_ID=evalhab_smoke_N0_k2500_mesa_me4_w4`, `SPLIT=val_unseen_600_s0`, `MAX_EPISODES=4`, `EVAL_WORKERS=4`, `HABITAT_GPU_MODE=mesa`, `LP_NUM_THREADS=8`.
- Local copies: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/evalhab_smoke_n0_mesa/` (summary, episodes, eval_meta, per-worker files, `logs/` incl. `egl_probe.log`, live `job_177637.{out,err}`, `sacct.txt`).

## Acceptance checks (all PASS)
| # | Check | Evidence |
|---|---|---|
| 1 | `sacct` | `COMPLETED 0:0`, elapsed `00:11:22`, MaxRSS `59,624,684K` = 56.9 GiB of 512 GiB, node `orchard-community-1` |
| 2 | Habitat preflight | `PREFLIGHT_OK habitat_sim 0.2.4`; staged sha256 OK for `r2rce_val_unseen_eval_assets` (`f9790a17...`), `nav_habitat024_env` (`c3986b89...`), `nav_mesa_llvmpipe_26.3.1` (`be6f6f8f...5ab5`) |
| 3 | Mesa EGL gate | `EGL_PROBE_OK gpu_device_id=-1 scene=zsNo4HB9uLZ shape=(128,128,3) mean=145.80` (non-black); 9 EGL devices enumerated, device 8 = `EGL_MESA_device_software` |
| 4 | Stub and env | every worker launch logs `habitat_pythonpath_prefix=.../habitat_numba_stub`; `eval_meta.json`: `habitat_numba=0.0.0+mesa_cpu_stub`, `libgl_always_software=1`, `lp_num_threads=8`, `habitat_gpu_mode=mesa` |
| 5 | Serialized 4-GPU loads | `[ready] w0 159s` → `w1 136s` → `w2 138s` → `w3 133s`, each launched only after previous `ready`; all 4 `WORKER_COMPLETE`, rc=0; peak VRAM 43.8 GiB/worker |
| 6 | FP32 GDN | `verified_fp32_count=72` on all 4 workers (bf16 params otherwise) |
| 7 | Blank-frame guard | `blank_frames_seen=0` (merged and per worker) |
| 8 | Merge | `--merge-only` → `[EVAL_COMPLETE merged]`; `num_episodes_expected=4`, `num_episodes_merged=4`, `duplicates=0`; 4 unique episode IDs (1722, 410, 1181, 11) over 4 scenes |
| 9 | Finite metrics | SR 0.00, SPL 0.00, OSR 0.25, NE 8.679 m, TL 14.19 m, nDTW 0.0392, SDTW 0.00, collision_rate 0.0 (0/227 forward); policy batch-1 p50 56.96 ms / p95 65.53 ms; e2e step p50 66.83 / p95 80.33 ms (800 timed steps) |
| 10 | Upload | `GCS_UPLOAD_DONE ... (verified summary.json episodes.jsonl eval_meta.json EVAL_COMPLETE)`; 13 objects + `logs/` under `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/evalhab_smoke_N0_k2500_mesa_me4_w4/` |
| 11 | No `/project` or `/home` writes | the payload only reads `/project/community/jjyeung/gcloud` into `/tmp/orch_177637/gcloud_cfg`; all staging and outputs go to `/tmp` and GCS; Slurm `--output/--error` go to `/tmp` |

## Finding for the 600-episode run (not a pipeline failure)
The policy never emits STOP: all 4 episodes hit `max_steps=200` with `stopped=False`; `stop` action count is 0 in every worker; `max_stop_prob` ≤ 0.010 (mean ≤ 0.00025). As a result, SR and SPL are structurally 0 with `min_stop_steps=0` and temperature 0. One episode (410) reached 1.50 m from the goal (OSR=1) but did not stop. Unless the STOP head or threshold changes, the 600-episode `val_unseen_600_s0` run will report SR≈0 for N0 k2500. Check the STOP head calibration and the training label balance before spending the full eval.

## Timing
Wall time is 11:22 total: about 1 minute staging, about 9.5 minutes of serialized cold loads (~2.3 minutes per worker), about 20 s per 200-step episode on Mesa, and 15 s of upload.
