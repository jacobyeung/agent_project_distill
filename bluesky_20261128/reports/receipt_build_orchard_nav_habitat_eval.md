# Receipt: portable Orchard 4× H100 closed-loop Habitat R2R-CE eval (2026-11-29)

**Verdict:** built, tested and staged. The eval assets, the relocatable `nav_habitat024` env and the new code tar are on GCS, and each passes a re-download `sha256sum -c`. All nav tests pass: **46/46 in p1cpu** (transformers 5.12.1) and **46/46 in tf530** (transformers 5.3.0) on trinity-2-28 (CPU only, torch 2.11.0+cpu, fresh tree). No Git, Slurm, GPU or deletion. Nothing was submitted to Orchard. Habitat EGL rendering on H100 is still untested; the launcher probes it at job start and fails closed.

## 1. GCS artifacts
| object | bytes | sha256 |
|---|---|---|
| `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval_assets/r2rce_val_unseen_eval_assets.tar.zst` | 675,569,215 | `f9790a170f7b72e6deec2de22e6c567841c69e7c3df608d7100fea5c4701c87d` |
| `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval_assets/nav_habitat024_env.tar.zst` | 535,977,714 | `c3986b8908cb7b083d1eda12e898ed25a9468a12073c95cc84322e88b8916712` |
| `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` (new) | 116,108 | `b19c7db688095665b11c56121624e88512165c7867c71f79efcf9a7d184db3f0` |
| `…/nav_e2e_code_v3_fsdp2.tar.zst.prev_evalhab` (+ `.sha256.prev_evalhab`) | 96,671 | `cb4a8b7867bd7cfb7386d5a13992cc5c66334e03eef0937cf0429168117e8b73` |

- The two asset tars total 1.21 GB (limit 2.5 GB). Each object has a `.sha256` sidecar.
- **Checks on every object:**
  - `zstd -dc | tar -tf -` returned rc 0/0.
  - Local and remote byte counts match (`gcloud storage ls -l`).
  - A streamed re-download matches the GCS sidecar hash.
  - For the code tar, the re-downloaded file also passes `cmp` against the local build.
- **Asset tar contents** (122 entries):
  - `navrun/`: `navrun/*.py` + `vendor`, `configs/`, `pyproject.toml`, `README.md`, and `out/lists/{rand100,val_unseen_600_s0,val_unseen_full_1839}.json`. Old `out/tables`, `out/rows` and videos are excluded.
  - `navrun_inputs/refs/` (`r2r_vlnce`, `r2r_vlnce_preprocessed`, `r2rie`) and `navrun_inputs/rand100/`.
  - `navrun_inputs/scenes/mp3d/<scene>/{.glb,.navmesh}`, for the 11 val_unseen scenes only.
- **Env tar contents** (37,270 entries): `nav_habitat024/`, with no `__pycache__`, `*.pyc` or `pkgs`. It also ships `nav_habitat024/hostlibs_glvnd/{libEGL.so.1,libOpenGL.so.0,libGLdispatch.so.0}`, copied from the 2-28 host. These are a fallback, used only if the Orchard host lacks glvnd.
- **Code tar:** repacked from the live object. It keeps the same 21 entries in the same order and appends `orchard_eval_nav_launch.sh` and `test_nav_eval_orchard.py`. Only `eval_nav_closed_loop.py` and `nav_policy_worker.py` differed between the live tar and the working tree. All 22 extracted files byte-match `/scratch/jjyeung/repo_distill_push`.
- **Transfers:** archives were built on `2-28:/scratch/jjyeung/nav_eval_build_20261129/` and pulled to 2-18 over `trinity-2-28.ib`.
- **Upload:** single-stream (`CLOUDSDK_STORAGE_{PROCESS,THREAD}_COUNT=1`), throttled with `pv -L 8m`, through `gcloud_orchard.sh` only.
- **Possible cap overshoot:** `pv 8m` means 8 MiB/s (8.4 MB/s), and gcloud reported 9.3–9.8 MiB/s averages. The asset upload may therefore have run slightly over the 8 MB/s internet cap, for about 2.5 min per tar. Future uploads should use `-L 7m`.
- Local copies are in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_eval_assets/`, with `build_on_2_28.sh`, `upload_eval_assets.sh` and logs.

## 2. Relocation and Habitat checks (trinity-2-28, `CUDA_VISIBLE_DEVICES=""`)
- `nav_habitat024` is a conda env (`conda-meta/`). The bindings' RPATH is `$ORIGIN`-relative (`$ORIGIN:$ORIGIN/../../../..:…`).
- `ldd` finds no missing library and no `/home` path. `libz`, `libstdc++` and `libgcc_s` come from the env, and `libEGL.so.1`, `libOpenGL.so.0` and `libGLdispatch.so.0` come from host glvnd (`/lib64`). The env ships no EGL/GL libraries of its own.
- **Relocation test:** the env tar was extracted to `/tmp/test_reloc_hab024`. Run with `LD_LIBRARY_PATH=$R/lib`, `import habitat_sim, numpy, scipy, quaternion` loads `0.2.4` from `/tmp/…`. `/proc/self/maps` holds no path from the original env.
- **Assets test:** the asset tar was extracted to `/tmp/test_reloc_assets`. `navrun.paths.INPUTS` resolves to the sibling `navrun_inputs`, and a CPU navmesh smoke passes (`CPU_NAVMESH_OK`, episode 7).
- **Under Python 3.9.18 with the real env and assets:**
  - `eval_nav_closed_loop` imports.
  - All 600 `val_unseen_600_s0` episodes resolve from the raw `val_unseen.json.gz`, across 11 scenes.
  - `aggregate_vln` matches the real `navrun.metrics.aggregate`.
  - A 2-shard run (fake sim and fake worker) plus `--merge-only` passes.
  - `_HabitatGpuProxy` sets `gpu_device_id` on the real `habitat_sim.SimulatorConfiguration`.
- **EGL on H100 (not testable here).** `habitat_sim.cuda_enabled=False`, so `gpu_device_id` is an EGL device index, not a CUDA index. The launcher therefore:
  - unsets `DISPLAY` and sets `MAGNUM_LOG=quiet` and `HABITAT_SIM_LOG=quiet`;
  - writes an NVIDIA EGL vendor JSON if `/usr/share/glvnd/egl_vendor.d/10_nvidia.json` is missing;
  - renders one real frame before the bundle pull (`egl_probe.py`). The probe sets `HABITAT_GPU_MODE`: `index` when EGL ignores `CUDA_VISIBLE_DEVICES` (worker w uses `gpu_device_id=GPU_LIST[w]`), `cvd` when EGL honours it (`gpu_device_id=0`). If both probes fail, it exits 4 with the probe log.

## 3. Code changes (`/scratch/jjyeung/repo_distill_push/`)
Pre-edit copies are in `bluesky_20261128/reports/evalhab_backup/*.prev_evalhab`.

**`work_nav_e2e_vla/eval_nav_closed_loop.py`**
- **Path resolution:**
  - `NAVRUN_ROOT` comes from `--navrun-root`, then `$NAVRUN_ROOT`, then the 2-28 default. The default is appended last, so a staged navrun always wins.
  - The split manifest defaults to the one shipped next to the script.
  - `--worker-python` falls back to `$NAV_WORKER_PYTHON`, and `--worker-pythonpath` to `$NAV_WORKER_PYTHONPATH`, before the trinity defaults.
  - `$NAV_WORKER_LD_LIBRARY_PATH` keeps the Habitat env's `LD_LIBRARY_PATH` (conda `libstdc++`) out of the PyTorch worker.
- **New flags:**
  - `--shm-dir`: default `/dev/shm`, else `$TMPDIR`. The filename includes GPU, worker index and PID.
  - `--ready-marker-file`: written atomically once the policy worker is ready.
  - `--habitat-gpu-device-id`.
- **Sharding:** `--worker-idx/--num-workers` evaluates `episodes[i::N]` in manifest order and writes `w{i}_episodes.jsonl` and `w{i}_meta.json`. The meta file holds the raw per-step policy and e2e latencies.
- **`--merge-only` fails closed** on any of:
  - a missing shard;
  - a mismatch in status, worker index, worker count, split, manifest sha256 or `max_episodes`;
  - assigned ids that differ from `expected[i::N]`;
  - any duplicate `episode_id`;
  - coverage that differs from the manifest selection;
  - workers that evaluated different bundles;
  - a full-split ordered-id sha256 mismatch.
- **Merge output:** `summary.json`, plus manifest-ordered `episodes.jsonl`, `eval_meta.json`, `eval_summary.json` and `EVAL_COMPLETE`. CIs come from a scene-clustered bootstrap over all pooled episodes. p50/p95 latency comes from all pooled steps.
- **SIGTERM** raises `SystemExit(143)`. `finally` closes Habitat and the worker: it sends quit without waiting for a reply, waits 3 s (15 s on normal exit), then terminates or kills. A SIGTERM during the cold load also reaps the worker.
- **Fail-closed checks on worker output:** an `error` reply, any non-finite `action_logits`, `action_probs`, `aux_polar` or `policy_ms`, or an `action_id` out of range.
- **Single-process mode** (no `--worker-idx`) still writes `episodes.jsonl`, `eval_summary.json` and `EVAL_COMPLETE`. One behaviour change: it now fails closed if a manifest episode is missing from the raw split. The old code dropped such episodes silently. All 600 and all 100 rand100 ids are present.

**`work_nav_e2e_vla/nav_policy_worker.py`**
- Both bundle types load through the existing loaders:
  - **N0/N1 FSDP2:** `nav_policy_config.json` + `dtype_manifest.json` + `policy_weights.safetensors` + `lm_config/` + `tokenizer/`.
  - **Spatial-V2:** `model_config.json` + `dtype_manifest.json` + `model_consolidated.safetensors` + `nav_bridge_config.json` + `tokenizer/`.
- **Brief vs. actual layout:** the brief named `policy_config.json`; the real file is `nav_policy_config.json`. The brief also named a Spatial-V2 `nav_head.safetensors`. No such file exists: the nav head sits inside `model_consolidated.safetensors`, as in `gs://…/nav_s2_v11_smoke10_r1/final_bundle/`.
- **Ready payload** now adds `bundle_format`, `da3_metric_exported` (from `model_config.json`, else `nav_bridge_config.json`), `nav_bridge_config_present`, `device`, `param_dtype`, `warmup_steps` and `warmup_ms`. `verified_fp32_count` is still recorded. If a bundle reports `da3_metric_exported=True`, the worker refuses it.
- **Fail closed:** a non-finite output during the untimed warmup emits `{"ready": false, "error": …}`. A non-finite timed step emits `{"error": …}`. Both exit with rc 3.

**`work_nav_e2e_vla/orchard_eval_nav_launch.sh`** (new)
- **Zero `/home` or `/project` writes.** `HOME`, `TMPDIR`, `XDG_*`, HF, torch, Triton, pip, `MPLCONFIGDIR` and `CLOUDSDK_CONFIG` all sit on node-local `/tmp`. `PYTHONDONTWRITEBYTECODE=1` is set, and the live GCS log mirror reads `/proc/${ORCH_MAIN_PID}/fd/{1,2}`.
- **Step order:**
  1. Stage the asset and env tars, each checked against its `.sha256`.
  2. Preflight A: import `habitat_sim`, `navrun` and the evaluator.
  3. Preflight B: EGL render probe.
  4. Detect the bundle type with an `ls` of `nav_bridge_config.json`, and stage DA3 src and deps for Spatial-V2 only.
  5. Preflight C: policy worker imports in e_sv.
  6. Pull the bundle and check it byte for byte against `gcloud storage du -s`. A `.tar.zst` bundle is checked against its sha256.
  7. Run `EVAL_WORKERS` shards. Each gets `CUDA_VISIBLE_DEVICES=GPU_LIST[w]`, taken from the job's own `CUDA_VISIBLE_DEVICES`. Worker w+1 starts only after `w{w}.ready` exists, with timeout `READY_TIMEOUT_S`.
  8. Monitor the shards and print progress every 60 s. The first non-zero shard exit stops every shard and exits 7.
  9. `--merge-only` (exit 8 on failure).
  10. Upload `summary.json`, `episodes.jsonl` and `eval_meta.json`, plus the shard files and logs, then check byte counts with `ls -l` (exit 9 on mismatch).
- On failure, logs go to `${GCS_DST}/failed_logs_j<job>/`.
- **Knobs:** `EVAL_WORKERS` (1), `SPLIT` (`val_unseen_600_s0` or `rand100`), `MAX_EPISODES` (0 = all), `MAX_STEPS`, `IMAGE_SIZE`, `FAST_DELTANET_BACKEND`, `ACTION_EXIT_LAYER`, `HABITAT_GPU_MODE`.
- **Results path:** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/<RUN_ID>/`, where RUN_ID defaults to `evalhab_<bundle run>_<split>_me<N>_w<W>_j<job>`.

**`spatial_v2/orchard_submit_gcs.sh`**
- New `eval_nav)` entry: `REL=work_nav_e2e_vla/orchard_eval_nav_launch.sh`, `TAR=${NAV_TAR}`, `EXTRA_TAR_DEFAULT=${S2_TAR}`, `--gpus-per-node=4 --cpus-per-task=32 --time=04:00:00`.
- Like `stage2` and `eval_qa`, it passes no `--account=mt01`, as the brief specified.

## 4. Tests (trinity-2-28, `/scratch/jjyeung/evalhab_tests_20261129/`)
| check | result |
|---|---|
| `bash -n` launcher / submit helper | rc 0 / rc 0 |
| p1cpu, transformers 5.12.1: `test_nav_e2e.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`, `test_nav_eval_orchard.py` | **46 passed**, 0 skipped (129 s) |
| tf530, transformers 5.3.0: same 4 files | **46 passed**, 0 skipped (126 s) |

The new `test_nav_eval_orchard.py` has 12 tests:
- **Path and shard logic:** navrun-root precedence, shard and shm-path helpers.
- **Aggregate parity** with `navrun.metrics.aggregate`, and resolution of the sibling `navrun_inputs`.
- **Sharded vs. single-worker:** 3 shards plus a merge give per-episode outcomes and pooled metrics identical to a single-worker run. The test also checks that pooled CIs equal `scene_clustered_bootstrap_ci` over all rows, and that pooled p50/p95 equal the percentiles over every shard's raw steps.
- **Merge fails closed** on a duplicate, a missing row, a missing shard, or a smoke-sized shard set used as the full split.
- **SIGTERM:** a worker blocked inside a step gives rc 143, and the worker PID is reaped in under 20 s.
- **Non-finite policy output** fails closed.
- **Real `nav_policy_worker.py` cold load of a tiny N0 bundle:** 72 FP32 GDN tensors, `legacy_nav`, a finite step. With NaN-corrupted head weights, `ready:false` and rc 3.
- **Real cold load of a tiny Spatial-V2 consolidated bundle:** 72 FP32 tensors, `da3_metric_exported=false`, `nav_bridge_config_present=true`, a finite step.
- **Launcher static checks:** no deletion words, every cache on `/tmp`, no `2>&1 | zstd` or `2>&1 | tar`.
- **Launcher dry run, `EVAL_WORKERS=2`,** with fake `gcloud`, fake `nav_habitat024` and fake e_sv pythons:
  - both preflights complete before the bundle pull;
  - `HABITAT_GPU_MODE=cvd` is chosen;
  - w1 starts only after w0 is ready, and the second cold load starts at least 1.5 s after the first;
  - the merged `summary.json`, `episodes.jsonl` and `eval_meta.json` are uploaded.
- **Launcher fail-closed:**
  - a w1 cold-load failure gives rc 7, no `summary.json` upload, and failure logs uploaded;
  - a corrupted env sidecar gives rc 4 before any bundle access.
- **`ORCH_SUBMIT_DRY_RUN=1 orchard_submit_gcs.sh eval_nav`:** the sbatch flags, REL, TAR and EXTRA tar are all checked.

Logs are in `2-28:/scratch/jjyeung/evalhab_tests_20261129/final/{bash_n,p1cpu,tf530,md5}.log/txt`. The tested files are md5-identical to the 2-18 working tree.

## 5. 4-episode Orchard Habitat smoke on `nav_e2e_N0_10pct_s17_k2500` (not submitted; run from the Orchard login node)
```bash
# Bundle exists only after JOB 177444 uploads; confirm first:
gcloud storage ls gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_10pct_s17_k2500_j177444/final_bundle/
ORCH_SUBMIT_DRY_RUN=1 \
GCS_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_10pct_s17_k2500_j177444/final_bundle \
EVAL_WORKERS=4 MAX_EPISODES=4 SPLIT=val_unseen_600_s0 \
RUN_ID=evalhab_smoke_N0_k2500_me4_w4 \
GCS_LIVE_LOG_URI=gs://cmu-gpucloud-jjyeung/orchard_live_logs/evalhab_smoke_N0_k2500_me4_w4 \
SBATCH_EXTRA="-J a15_nav_evsm --time=00:45:00" \
bash spatial_v2/orchard_submit_gcs.sh eval_nav      # drop ORCH_SUBMIT_DRY_RUN=1 to submit
```
- **What it runs:** 1 episode per GPU, with serialized cold loads, a merge and the upload. Results go to `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/evalhab_smoke_N0_k2500_me4_w4/`.
- **Expected wall time:** staging dominates (1.2 GB of assets, plus the bundle and four cold loads), so expect more than 2 min.
- **Signs of a healthy smoke run:**
  - `PREFLIGHT_OK habitat_sim 0.2.4`
  - `EGL_PROBE_OK`
  - `HABITAT_GPU_MODE=<index|cvd>`
  - four `[ready] w<i>` lines
  - `[summary] {"num_episodes": 4 …}`
  - `GCS_UPLOAD_DONE`
- **Full eval:** the same command with `MAX_EPISODES=0` (all 600) and `SBATCH_EXTRA="-J a15_nav_evhab"`. It works for N0, N1 or a Spatial-V2 `final_bundle`; Spatial-V2 is detected automatically and DA3 is staged for it.

## 6. Open items
- **EGL on H100 is unverified.** The first Orchard smoke is the real test. If the probe fails, `logs/egl_probe.log` lands in `${GCS_DST}/failed_logs_j<job>/`.
- **Upload rate:** see §1. `pv -L 8m` probably ran slightly over the 8 MB/s cap.
- **False deletion rows:** the rm_guard hook queued 2 false-positive rows in `/home/jjyeung/agent_project/agent/PENDING_USER_COMMANDS.md`. They came from my edit commands that contained the literal deletion-word check, `"rm \""`, and nothing was deleted. Please skip both rows.
- **RGB buffer files:** one ~196 KB buffer per shard accumulates under `/dev/shm/a15_nav_evalhab_<job>/` (no deletion).
- **No cross-check:** no independent cross-check agent was run on this build.
