# Receipt: Orchard Stage-4a LIBERO closed-loop eval smoke ms4 (JOB 177439)

**Verdict: PASS.** Both cells ran 1 task x 1 episode in closed-loop MuJoCo and merged into `eval_summary.json`, with no manual `VLA_LOG_DIR` override.

## Submission
- One submission via `orchard_submit_gcs.sh vla_libero_s2` (dry run checked first). `GCS_CODE_TAR=gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst` (GCS `.sha256` = `4ed8c67ab2d6c5c714995e960a8e4703cb381d69f26f4257559090e8a6058e57`); `GCS_EXTRA_CODE_TAR=.../spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst`.
- Before submission the queue held only `preempt` 174491/174492 (both untouched). No Stage-2 launch.

## 1. Slurm
| Field | Value |
|---|---|
| State | `COMPLETED 0:0` |
| Elapsed | `00:08:25` (00:31:00Z to 00:39:24Z) |
| MaxRSS (batch) | `86897360K` = 82.9 GiB of 512 GiB (16%) |
| Node | `orchard-community-1` |

## 2. Runtime markers (live log)
- `SPLIT_EVAL_ENV=1` (client `envs/e_lb/bin/python`, policy `envs/e_sv/bin/python`).
- `[preflight] eval client OK python=3.10.22 torch=2.6.0+cpu mujoco=3.2.3 robosuite=1.4.0`; policy preflight OK (`torch=2.6.0+cu124`, `transformers=5.3.0`).
- `single_checkpoint_verified=true` (`model_consolidated.safetensors` only, `extra_safetensors=[]`), `da3_metric_exported=false` (`da3_metric_tensor_count=0`).
- FP32 receipt: `deltanet_fp32_count=72` / `deltanet_expected=72`; canonical-contact FP32 params 26; geo_to_base FP32 params 20.
- `policy_runtime.mode=subprocess_worker`, worker on `cuda`, bf16, `fast_deltanet_backend=triton_fwdsub`, `action_exit_layer=24`, `chunk_size=8`, `action_dim=7`, cold load `155.4 s`.

## 3. Cells in `eval_summary.json`
| Cell | `installation_kind` | Task id | Steps | Success | p50 / p95 / p99 ms | IPC p50 / p95 ms |
|---|---|---|---|---|---|---|
| `libero_spatial:1` | `libero_master` | 0 | 220 | 0/1 | 148.7 / 155.7 / 228.2 | 153.8 / 161.0 |
| `plus_camera:libero_spatial` | `libero_plus` (Camera Viewpoints) | 608 | 220 | 0/1 | 145.9 / 152.3 / 178.2 | 151.8 / 158.0 |

- PEP-420 fix confirmed: `libero_module_file` resolves to `.../LIBERO-master/libero/libero/__init__.py` and `.../LIBERO-plus-main/libero/libero/__init__.py`.
- `plus_camera_ids_sha256=9be97c3a...f658` equals `sha256sum` of `/project/community/jjyeung/45e92888780e/kit/plus_camera_ids.json` on Orchard. `task_classification_match=true` (pinned = live `faa87cce...`).
- Action chunks: both episodes ran the full 220-step horizon with no Traceback, NaN or non-finite messages in `.out` or `.err`, and every per-step latency is finite (27 batch-1 calls per cell). The summary has no explicit action-finiteness field, so this check rests on that indirect evidence.
- 0/1 success is the expected smoke result for the `smoke20` checkpoint; this run checks the pipeline, not policy quality.
- Zero writes to `/project` or `/home`: LIBERO configs went to `/tmp/a15_vla2_177439/libero_cfg_{master,plus}`, and all outputs went to `/tmp` then GCS. Orchard `find -maxdepth 2 $HOME` and `find -maxdepth 3 /project/community/jjyeung` returned no files modified between 00:30Z and 00:40Z.

## Observations (non-blocking)
- The top-level `latency` block repeats the last cell (`plus_camera`, count 27); it does not pool the two cells (54 calls). Per-cell figures live in `latency_by_cell`.
- Per-cell latency p50 is 146–149 ms (`gate_le_150ms=false` because p95 > 150 ms; `target_le_140ms=false`).
- Episode files are named `w0.jsonl` per cell, not `episodes.jsonl`.
- The robosuite "No private macro file" warning and the `TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD` UserWarning are expected.

## Artifacts
- Local: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_eval_smoke_ms4/` (`eval/eval_summary.json`, `eval/{libero_spatial,plus_camera_libero_spatial}/{summary.json,w0.jsonl}`, `job_177439.{out,err}`, `sacct.txt`).
- Submission record: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_eval_smoke_ms4_submit.txt`.
- GCS: `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/evalonly_s4_vla2_smoke20_r5_ms4/eval/`.
