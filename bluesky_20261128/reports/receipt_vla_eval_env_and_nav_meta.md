# Receipt: Stage-4a LIBERO eval env split (`e_lb` client + `e_sv` worker), `EVAL_ONLY_BUNDLE_GCS`, Stage-4b nav metadata (2026-11-29)

**Verdict:** both red flags were real and are fixed. Tests pass 39/39 in `p1cpu` (transformers 5.12.1) and 39/39 in `tf530` (transformers 5.3.0). Both code tars were rebuilt, uploaded and re-verified. No Slurm job, GPU, Git, deletion, or write to Orchard `/project` or `/home`.

## 1. Orchard probe (one batched read-only `ssh orchard 'bash -s'` on `orchard-login-001`)
Raw output: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_eval_env_probe/probe_out.txt` (script: `probe.sh`).

| module | `e_lb` | `e_sv` |
|---|---|---|
| python | 3.10.22 | 3.10.22 |
| torch | 2.6.0+**cpu** | 2.6.0+cu124 |
| transformers / safetensors / timm / av / peft | **missing** | 5.3.0 / 0.8.0 / 1.0.30 / 12.3.0 / 0.21.2 |
| mujoco / robosuite / bddl | 3.2.3 / 1.4.0 / present | **missing** |
| numpy / scipy / PIL / cv2 / imageio / h5py | 1.24.4 / 1.15.3 / 12.3.0 / 4.8.1 / 2.38.0 / 3.16.0 | 1.26.4 / 1.15.3 / 12.3.0 / 4.11.0 / 2.38.0 / missing |
| einops / omegaconf / PyOpenGL | 0.8.2 / 2.4.0 / 3.1.7 | 0.8.2 / 2.4.0 / missing |

- **Case A.** No single env can both load Spatial-V2 and run MuJoCo.
- The old launcher would have crashed at `from geo_to_base import ...` (`safetensors`) as soon as Section 8 ran under `e_lb`.
- The kit uses the same split. `eval_ckpt.sh` runs `vl_server.py` in `train_env` (`e_sv`) and `vl_eval.py` in `sim_env` (`e_lb`).
- `kit/vl_env.sh` `sim_env`:
  - `PYTHONPATH=$K/shims:$LIBERO_HOME:$SV:$K`
  - `LIBERO_CONFIG_PATH=$V/cfg/{libero,plus}`
  - `MUJOCO_GL=${MUJOCO_GL:-$(cat $V/st/gl || echo egl)}` and `PYOPENGL_PLATFORM=$MUJOCO_GL`
  - `LD_LIBRARY_PATH` gets `$V/osmesa/lib` when that directory exists.
- `kit/plus_camera_ids.json` exists (13,860 B).
  - Keys: `task_classification_sha256`, `source_tarballs`, `categories`, `ids`, `counts`, `total`.
  - `ids` sizes: `libero_spatial` 376, `libero_object` 396, `libero_goal` 408, `libero_10` 419.

## 2. Fix: `work_vla_libero_s2/` (in `/scratch/jjyeung/repo_distill_push` on trinity-2-18)
- **`libero_policy_worker.py` (new; runs in `e_sv`):**
  - Loads `SpatialV2LiberoPolicy` once (strict FP32 GDN + `LearnedGeoToBaseSE3Aligner` + `CanonicalContactHead`).
  - Each predict runs `forward_unified(K=None, world_to_base_T=None, base_transform_valid=None, allow_full_prompt_slots=True)`.
  - Protocol: newline-delimited JSON on stdin; `IPC_JSON:` replies on a private dup of fd 1. All other prints go to stderr.
  - Request: base64 raw uint8 `agentview_rgb` / `wrist_rgb`, `proprio[8]`, `gripper_vel[3]`, `instruction`.
  - Reply: `action_chunk`, `latency_ms` and pose-free diagnostics.
  - Ready receipt: `single_checkpoint_verified` (one weight file + config + the bundle's own aligner, no extra safetensors), `da3_metric_exported=False` (from the config and a safetensors header scan), `fp32_receipt`, device/dtype and versions.
  - Any failure returns `ok:false` with the traceback, and the client raises.
- **`eval_spatial_v2_libero.py`:**
  - The model stack (`geo_to_base`, `spatial_v2`, `train_spatial_v2_libero`) is imported lazily inside `SpatialV2LiberoPolicy`, so the module imports in `e_lb`.
  - New `RemoteSpatialV2LiberoPolicy` is selected by `--policy-python`. It keeps the per-step dt=1 velocity tracker and chunk buffer on the client, using the inherited `step_env_action`.
  - Without `--policy-python`, the in-process path is unchanged.
  - `ROOT` is now `Path(__file__).resolve().parent.parent` first.
  - `--plus-camera-ids` is an alias of `--plus-camera-ids-json`. Its default is the Orchard kit path, not the Trinity path.
  - A missing ids file, or one without the requested suite, fails closed.
  - Per-cell receipts now record the ids-file sha256 and whether it matches the live `task_classification.json`.
  - New smoke caps: `--max-tasks` / `--max-episodes-per-task`, both 0 by default, so full eval is still 500 + 376 episodes.
  - `--device auto`: the old default would have resolved to `cpu` under `e_lb`'s CPU torch.
- **`orchard_vla_libero_s2_launch.sh`:**
  - **`EVAL_ONLY_BUNDLE_GCS`:** skips the Stage-3 bundle, data, subset and decode preflights and Sections 5–7. It downloads the bundle into `${EXPORT_BUNDLE_DIR}` and checks for `model_config.json` + `dtype_manifest.json` + `model_consolidated.safetensors` (or `bundle_config.json` + `model.safetensors`), plus `geo_to_base_*`, `action_norm.json` and `tokenizer/`. It fails closed if GCS `du -s` bytes differ from the local file-byte sum, then forces `RUN_EVAL=1`. The /tmp floor is 80 GiB.
    - The du format was checked on the real smoke20_r5 bundle: 43,346,873,496 B, which is 43,326,875,023 B of top-level objects plus 19,998,473 B of `tokenizer/`.
  - **Split env:** when `EVAL_PYTHON_BIN != PYTHON_BIN`:
    - Each cell's client runs `e_lb` with `--policy-python ${PYTHON_BIN} --policy-pythonpath ${PYTHONPATH}`. The worker gets `CODE_ROOT`, `SCRIPT_DIR`, DA3 src and DA3 deps.
    - The client gets `PYTHONPATH=<cell LIBERO root>:kit/shims:CODE_ROOT:SCRIPT_DIR`, with no DA3 deps shadowing `e_lb` packages.
    - An `e_lb` import preflight (numpy, torch, mujoco, robosuite, bddl, eval client) runs first.
  - `--plus-camera-ids ${ORCHARD_LIBERO_ROOT}/kit/plus_camera_ids.json` is passed when the file exists. It is fatal when a `plus_camera:` cell is requested without it.
  - `EVAL_MAX_TASKS` / `EVAL_MAX_EPISODES_PER_TASK` map to the new caps.
  - Eval env follows the kit: `MUJOCO_GL` from `st/gl` (else `egl`), `PYOPENGL_PLATFORM`, osmesa `LD_LIBRARY_PATH`.
  - Eval processes also get `MESA_SHADER_CACHE_DIR` and `__GL_SHADER_DISK_CACHE_PATH` under `${CACHE_ROOT}`, `HOME=${WORK_ROOT}/fake_home` and `PYTHONNOUSERSITE=1`.
  - Writes: only `${WORK_ROOT}` (/tmp) and GCS. `/project` paths are read-only inputs (env pythons, kit, src, cfg, gcloud cfg copy source).
  - The eval upload now runs `cp -r ${EVAL_DIR} ${GCS_OUT_PREFIX}/` and verifies `${GCS_OUT_PREFIX}/eval/eval_summary.json`.

## 3. Fix: `work_nav_e2e_vla/` (the 3 notes from JOB 177306)
1. `orchard_nav_s2_launch.sh`: `FREEZE_QWEN_VISION="${FREEZE_QWEN_VISION:-1}"`.
   - The comment states that the freeze covers only `lm.model.visual` (ViT + merger).
   - Vision LoRA, LM LoRA, the Spatial-V2 projectors and the nav head stay trainable.
   - `0` cannot unfreeze a bundle that already has `freeze_qwen_vision=true`.
   - Training behavior is unchanged for the Stage-3 bundles in use, which were already frozen.
2. `spatial_v2_nav_bridge.py`: new `stamp_export_metadata()`. After export, rank 0 writes `da3_metric_exported: false`, `weight_storage_dtype` (from the safetensors header: `"float32"`, or `"mixed"`) and `weight_storage_dtype_counts`.
   - Destinations: `model_config.json`, `nav_bridge_config.json` and the export info.
   - The loader reads config fields by name and sha-checks only the weights, so load paths do not change.
3. `train_nav_vla.py` cold-reload receipt keeps `export_dtype` and adds `compute_dtype` (BF16 on CUDA), `weight_storage_dtype`, `weight_storage_dtype_counts` and `da3_metric_exported`.
4. The watcher note was already handled by the `sacct`-keyed watcher. No code change.

## 4. Tests (trinity-2-28, `CUDA_VISIBLE_DEVICES=""`, torch 2.11.0+cpu)
- Test tree: a fresh copy of the trinity-2-18 tree at `2-28:/scratch/jjyeung/test_vla_evalenv_20261129/code`. The 2-28 `repo_distill_push` is stale and was not touched.
- Logs: `.../test_vla_evalenv_20261129/{p1cpu,tf530}.log`.
- Results:
  - Full run: `test_vla_libero_s2.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`: **39 passed** in `p1cpu` (5.12.1) and **39 passed** in `tf530` (5.3.0).
  - After the du-prefix hardening, the launcher and plus-ids tests were rerun: 3/3 pass in both envs.
- New tests:
  - `test_libero_policy_worker_subprocess_roundtrip_matches_in_process`: the worker subprocess chunk is **bit-identical** to the in-process chunk. Ten simulator steps with `replan_steps=4` give identical actions and dt=1 velocities. The ready receipt shows `single_checkpoint_verified` true and `da3_metric_exported` false. A bad request fails closed. A CLI `--policy-python` offline smoke writes `policy_runtime.mode=subprocess_worker`.
  - `test_eval_client_imports_no_model_stack_and_plus_ids_fail_closed`: a fresh `import eval_spatial_v2_libero` loads no transformers, safetensors or spatial_v2. `ROOT` is portable. Plus-camera ids fail closed. The smoke flags parse.
  - `test_orchard_launcher_eval_only_bundle_split_env_dry_run`: `bash -n`, then a full launcher run with a fake `gcloud` and fake `e_lb`/`e_sv` interpreters.
    - No training or data staging happens.
    - The bundle pull and du check run.
    - There are two client calls (LIBERO-master, then LIBERO-plus-main), each with `--policy-python`, the caps, `--plus-camera-ids`, fake HOME, EGL, kit shims and no DA3 deps.
    - The eval upload lands.
    - A missing ids JSON is fatal.
  - `test_safetensors_storage_dtype_summary_and_nav_launcher_freeze_default`, plus new assertions in the nav export test and the CLI cold-reload test.
  - The existing multi-cell merge test now passes an explicit ids JSON.
- Not tested: real MuJoCo, EGL, `e_lb` torch 2.6 and LIBERO imports. That is what the Orchard smoke below is for.

## 5. Code tars (canonical submit-helper paths)
- The brief's `spatial_v2/stage2_data_v1/{vla_libero_s2_code_v1,nav_e2e_code_v3_fsdp2}.tar.zst` paths do not exist, and `orchard_submit_gcs.sh` never fetches them.
- I updated the paths jobs actually use and created no duplicate copies.
- Before the repack, the deployed tars were byte-identical to the local pre-edit files.

| tar | sha256 | bytes | previous kept as |
|---|---|---|---|
| `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst` (7 files; adds `libero_policy_worker.py`) | `156de8ad189495ce4074b7b4ab566b6fce002f300c1111991fd2248cd027e5e9` | 71787 | `.prev_evalenv` (sha `f51ba44d…`) + `.sha256.prev_evalenv` |
| `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` (22 entries) | `1727f5fc81b2fd35e95e61630f5bbba0b1d75ec8bf7c463184c2c725149883d5` | 96200 | `.prev_meta` (sha `82af2f52…`) + `.sha256.prev_meta` |

- Both tars were built without `2>&1` in the pipe.
- Each passed `zstd -dc | tar -tf -` (rc 0) and a byte compare against the source tree.
- Each was re-downloaded and passed `sha256sum -c`: OK.
- Build/verify dirs: `/scratch/jjyeung/vla_evalenv_repack_20261129/{new,new2,verify,verify2}`.
- Pre-edit file copies: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_eval_env_probe/*.prev_{evalenv,meta}`.

## 6. MuJoCo closed-loop smoke on `s4_vla2_smoke20_r5` (not submitted; run from the Orchard login node)
```bash
ORCH_SUBMIT_DRY_RUN=1 \
EVAL_ONLY_BUNDLE_GCS=gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r5/vla_consolidated_bundle \
EVAL_CELLS=libero_spatial:1,plus_camera:libero_spatial EVAL_MAX_TASKS=1 EVAL_MAX_EPISODES_PER_TASK=1 \
RUN_ID=evalonly_s4_vla2_smoke20_r5_ms1 \
GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/evalonly_s4_vla2_smoke20_r5_ms1 \
SBATCH_EXTRA="-J a15_vla2_evsm --time=01:30:00" \
bash spatial_v2/orchard_submit_gcs.sh vla_libero_s2      # drop ORCH_SUBMIT_DRY_RUN=1 to submit
```
- What it runs: 1 episode of LIBERO-master task 0, then 1 episode of the first pinned LIBERO-plus-main Camera Viewpoints id.
- Results go to `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/evalonly_s4_vla2_smoke20_r5_ms1/eval/`.
- Expected wall time is about 15–25 min, not 3: a 43 GB bundle pull, plus one worker cold load per cell, plus about 3 min of rollouts. The MuJoCo time itself is about 3 min.
- Pass criteria:
  - `[preflight] eval client OK ... mujoco=3.2.3`
  - Worker ready with `single_checkpoint_verified=true`
  - Both cells' `summary.json` show `libero_binding.installation_kind` as `libero_master` and `libero_plus` respectively.
  - `eval_summary.json.policy_runtime.mode=subprocess_worker`, with finite latencies.
- The job keeps the helper's default 4 GPUs for `adv_4gpu_qos` but uses only GPU 0.

## Open items
- `kit/shims` is on the `e_lb` client `PYTHONPATH`, mirroring the kit's `sim_env`, but its contents were not inspected. Set `EVAL_KIT_SHIMS=0` to drop it if the smoke shows a conflict.
- `/scratch/jjyeung/orch_home_distill/work_{vla_libero_s2,nav_e2e_vla}` (the old mirror copies on 2-18) were left as they were. The tars and tests use `repo_distill_push`.
