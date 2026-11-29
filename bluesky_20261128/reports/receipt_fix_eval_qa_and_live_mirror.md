# Receipt: fix JOB 177264 eval bug, BF16 cold-load FP32 preservation, /proc live-log mirror, Stage-3 peak VRAM, Stage-4a LIBERO launcher

Lane `spatial_v2_v11/fix_eval_qa_and_live_mirror`, 2026-11-29. No Orchard job submitted, no Git, no deletions, no GPU use (tests ran CPU-only with `CUDA_VISIBLE_DEVICES=""` on `trinity-2-28`). `work_nav_e2e_vla/*.py` untouched.

## 1. JOB 177264 root cause, fixed
- `spatial_v2/eval_7bench_qa.py` `load_adapter`: `cnt, _protected = model.verify_fp32_deltanet(expected_count=...)`. A `RuntimeError` from the check becomes `BundleVerificationError`, and `cnt` must be positive and equal 72 on non-tiny bundles. The old `if bad: raise` treated the protected-name list as a violation list.
- `BENCHMARKS["egoexo4d_2ab"]["expected_count"]` 210 → 205. The GCS `stage3_eval_v1/manifests/egoexo4d_2ab.jsonl` has 205 rows.
- New test `test_stage3_eval.py::test_real_stage3_bundle_load_adapter_bf16_and_one_item` exports a real tiny Stage-3 bundle with `AuxSlotReadout` and frozen vision. It calls the real `load_adapter(dtype=bf16)`, evaluates one DSI frames item, and runs `cmd_run` end to end. The test stubs only the tokenizer. Against the old `eval_7bench_qa.py` it fails with the exact 177264 error (`GDN params not FP32 after cold load: [...A_log, ...dt_bias, ...norm.weight]`).

## 2. BF16 cold load keeps FP32 tensors bit-exact
- `train_stage2.py::cold_load_consolidated_bundle`: with `dtype` set, it now attaches the optional heads (`model.attach_heads_for_state_dict(sd)`), casts with `model.to(dtype=...)`, sets `log_gamma_donor` to FP32 and enforces GDN FP32, all **before** `load_state_dict(sd, strict=True)`. The final move is device-only: `model.to(device=device)`.
- `stage2_model.py`: the head auto-attach logic moved out of `load_state_dict` into `attach_heads_for_state_dict()`, which `load_state_dict` still calls (same behaviour).
- What the old code actually lost: the model's `.to()` snapshot already kept the 72 GDN tensors exact, so the loss was `scale_donor.log_gamma_donor`, which was rounded through BF16. In addition, `AuxSlotReadout` was attached in FP32 and only cast to BF16 afterwards.
- New test `test_spatial_v2_v1.py::test_cold_load_bf16_keeps_fp32_gdn_and_donor_bit_exact` uses probe value `1.0 + 1e-6`. It checks that all 72 GDN tensors and `log_gamma_donor` are bit-exact in FP32, that `AuxSlotReadout` and the embeddings are BF16, and that the dtype map equals the model's own `.to(bf16)` map. Against the old `train_stage2.py` it fails: `log_gamma_donor` 1.000001 → 1.0.

## 3. Stage-3 `forkserver` and peak VRAM
- `forkserver` loader, `EpochRolloverIterator` and the rollover `gc` / `malloc_trim` were already ported. Added: `gc.collect()` + `_malloc_trim()` after the final `data_iter` close.
- Added `cuda_peak_mem_gib()`. `peak_alloc_gib` and `peak_reserved_gib` now go into every step record (`train_log.jsonl`), the mem print line and `run_summary.json`. `run_summary.json` also records `dataloader_mp_context`.
- Tests: new `test_stage3_core.py::test_stage3_loader_forkserver_rollover_and_cuda_peak_keys` (forkserver context, 2 rollovers, close, CPU zeros), plus peak-key asserts added to the 2-rank FSDP2 Stage-3 test.

## 4. Private-/tmp live-log mirror (submit helper + 6 launchers)
- The submit payload exports `ORCH_MAIN_PID=$$`. Every launcher sets `ORCH_MAIN_PID=${ORCH_MAIN_PID:-$$}`.
- `orch_log_snapshot` `cat`s `/proc/${ORCH_MAIN_PID}/fd/{1,2}` when that fd is a readable regular file, falling back to `ORCH_LOG_OUT` / `ORCH_LOG_ERR`. It writes to `${ORCH_MIRROR_DIR:-$WORK_ROOT}/_mirror.{out,err}` (the helper uses `${W}`) and only when the source is non-empty. Then `gcloud storage cp` uploads the regular file.
- `orchard_eval_qa_launch.sh` changes:
  - adds the `egoexo4d_2ab_frames.tar` media tar (present in GCS);
  - adds `SHARD_STAGGER_S` (default 15 s) between shard starts;
  - passes `EVAL_EXTRA_ARGS` through to every shard;
  - installs the EXIT trap on every exit. The trap tars `${LOG_DIR}` and uploads it to `${GCS_LIVE_LOG_URI}/job_<id>_shard_logs.tar`, and on rc≠0 also to `${GCS_OUT_URI}/fail_logs/job_<id>_shard_logs.tar`.
- Local fake-gcloud end-to-end test (`runs/fix_eval_qa_live_mirror/mirror_test/run_mirror_test.sh`). The payload comes from `ORCH_SUBMIT_DRY_RUN=1` and runs as `bash -c 'echo main_pid=$$; exec payload'`, then `exec`s the eval launcher; stdout/stderr go to files, and the `/tmp/a15_s3_eval7_990001.{out,err}` paths do not exist. Results:
  - the uploaded `job_990001.out` starts with the pre-`exec` `main_pid=` line, so the PID and fd survive both `exec`s;
  - `.err` carries `FATAL: At least one shard failed`;
  - both shard-log tars hold the fake shard tracebacks.
- Pipe mode (stdout is a pipe) finishes in 1.2 s with no hang: `.out` is skipped and `.err` is uploaded.

## 5. Stage-4a LIBERO launcher
- `orchard_submit_gcs.sh` `vla_libero_s2`: `EXTRA_TAR_DEFAULT=${S3_TAR}`.
- `orchard_vla_libero_s2_launch.sh` changes:
  - default envs: `E_SV`, `PYTHON_BIN=${E_SV}/bin/python`, `E_LB`, and `EVAL_PYTHON_BIN` (defaults to `PYTHON_BIN`);
  - stages DA3 src/deps from `GCS_DATA_BASE`;
  - sets `PYTHONPATH=${CODE_ROOT}:${SCRIPT_DIR}:${DA3_SRC_DIR}:${DA3_DEPS_DIR}`;
  - runs an import preflight (`torch, transformers, addict, depth_anything_3, spatial_v2.stage2_model, work_vla_libero_s2.geo_to_base`) **before** the bundle download;
  - when `GCS_LIBERO_TAR` is unset, reads the read-only Orchard LeRobot set `${ORCHARD_LIBERO_ROOT}/data/lerobot/libero_spatial_no_noops_1.0.0_lerobot` with `--subset-json ${ORCHARD_LIBERO_ROOT}/kit/subsets/${SUBSET}.json`. `libero_contact_dataset._load_from_lerobot_dir` selects episodes by the parquet `episode_index` from the subset `episodes` list, so no rebuild or copy is needed;
  - adds a fail-closed preflight that every subset episode's parquet exists;
  - defaults `LIBERO_MASTER_ROOT` / `LIBERO_PLUS_ROOT` to `${ORCHARD_LIBERO_ROOT}/src/...` when those directories exist;
  - makes the bundle upload fail closed (missing bundle is fatal, `gcloud ls` verifies), with `SKIP_GCS_UPLOAD=1` as the local opt-out.
- Local flow test from the repacked vla + s3 tars (`mirror_test/run_vla_test.sh`), three modes:
  - `upload`: preflight → DA3 → bundle → Orchard subset → train → `FATAL: Training finished without an exported bundle`;
  - `skip`: rc 0;
  - `missing_ep`: `FATAL: LIBERO subset preflight failed`.

## 6. Verification
- `bash -n` passes on all 7 `.sh` files.
- Synced 14 files to `trinity-2-28.ib:/scratch/jjyeung/orch_home_distill/`; md5 matches for all 14. The previous remote versions are in `trinity-2-28:.../runs/fix_eval_qa_live_mirror/remote_prev/prev_files.tar`, and they matched the local pre-edit copies.
- CPU pytest on `trinity-2-28` (`runs/fix_eval_qa_live_mirror/pytest_full2/` there):

| env | suites | result |
|---|---|---|
| p1cpu (torch 2.11.0+cpu, transformers 5.12.1) | `test_spatial_v2_v1.py`, `test_stage3_core.py`, `test_stage3_eval.py`, `test_vla_libero_s2.py` | 117 passed (163.5 s) |
| p1cpu | `test_nav_qwen35_fsdp2.py` (needs `work_nav_e2e_vla` on `PYTHONPATH`) | 4 passed |
| tf530 (transformers 5.3.0) | same 4 suites | 117 passed (162.2 s) |
| tf530 | `test_nav_qwen35_fsdp2.py` | 4 passed |

- Negative checks: each of the two new tests fails against the pre-fix code (old `eval_7bench_qa.py` and old `train_stage2.py` respectively).
- GCS code tars: before upload, the GCS sidecars still matched the `*.prev_m2` copies, so no concurrent upload had happened. Each repacked tar keeps the member list of its previous version and refreshes only this lane's files. No other member differs from the working tree. All four were uploaded with `gcloud_orchard.sh`, re-downloaded, and passed `sha256sum -c`. The sidecars are now in `<sha>  <basename>` format.

| object | bytes | sha256 |
|---|---|---|
| spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst | 341,479 | a340c2e41dc3e4a703daee076f0d405bf3bc50e3938a4d1ab0d23c007370346d |
| spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst | 400,891 | bfa3d00ac5392a796dd344a3d9a4905f76e416b30a4b9fc708efa6faaea7c51e |
| nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst | 92,411 | 3e09b13ea51f342e1063fddeb91d109dbfdf9772c0253b6c7060ff98b37c3aa5 |
| vla_libero/code/vla_libero_s2_code_v1.tar.zst | 52,383 | 09e2841aeaf40f72ead99f9cfdb579e26805861f8c8072ea99a0661f9cb8ef00 |

- The previous tars are kept as `bluesky_20261128/logs/*.tar.zst{,.sha256}.prev_m2`, and the original launchers are in `runs/fix_eval_qa_live_mirror/orig/`.

## Open risks
- `egoexo4d_2ab` will still fail media preflight. Its rows carry `media.frames_dir` / `frames` / `frame_name_fmt` (multi-camera EgoExo), but `stage3_data.resolve_eval_media` has no branch for those keys, and the rows have no `frame_paths`. Adding the tar and the count does not make the benchmark runnable. It needs a resolver branch before anyone puts it in `BENCHMARKS`.
- The subset JSON's `episodes` must be full-set episode indices. `kit/build_subset.py` builds the subset from the full set, so they should be, but I did not read the Orchard subset JSON (no Orchard access in this lane). The preflight catches missing IDs but not a different index space.
- A launcher failure between the payload's `exec` and the launcher's own mirror install (gcloud-config copy) still sends no log to GCS, because the payload clears its EXIT trap before `exec`.
- Not reproducible on CPU: H100 BF16 memory and runtime at the 20x20 grid, the real tokenizer decode, and the member names inside the real media tars.
