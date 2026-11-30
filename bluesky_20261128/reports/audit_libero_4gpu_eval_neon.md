## Verdict: `CONDITIONAL` (0 P0, 4 P1)

Safe to launch 4-GPU bf16 Slurm evals on fresh `/tmp` `--out-dir`s (Slurm job cgroups reap any orphaned `e_sv` workers on fatal exit, and zero `/home` or `/project` writes occur). Address P1-1 and P1-2 before relying on local non-Slurm runs or cross-run `--out-dir` resume.

---

## Verified Findings

### P0
None verified across the three audited files.

### P1
1. **Sibling failure orphans `libero_policy_worker.py` (`e_sv`) subprocesses** — `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh:606,621-622`, `work_vla_libero_s2/eval_spatial_v2_libero.py:582-594,1717-1719`
   - `run_eval_cell` sends `kill -TERM "${pids[$w]}"` only to the `e_lb` client PID (not a process group).
   - `eval_spatial_v2_libero.py` registers no `SIGTERM` handler (`atexit.register(self.close)` at `:594` and `finally: policy.close()` at `:1718` do not run on default `SIGTERM`).
   - On worker failure, sibling `e_sv` policy workers stay alive holding GPUs/RAM—and the inherited `2> >(sed ...)` stderr pipe (`stderr=None` at `:583`, `dup2(2,1)` at `libero_policy_worker.py:50`)—until finishing their current 2–4 min load/warmup or forward and hitting stdin EOF / stdout `BrokenPipeError`. Slurm reaps them when the job exits; non-Slurm/local runs leak them.
   - Secondary: with `EVAL_WORKER_STAGGER_S > 0`, a worker failing during the launch loop (`:601-609`) does not stop remaining workers from sleeping and spawning before the monitor loop (`:610`).
   - **Fix**: install a `SIGTERM` handler in `eval_spatial_v2_libero.py` raising `SystemExit(143)` (so `finally: policy.close()` runs), or launch each worker in its own process group (`setsid`) and `kill -TERM -- -"$pid"`.

2. **Resume `_load_worker_meta` silently mixes different bundles in one `--out-dir`** — `work_vla_libero_s2/eval_spatial_v2_libero.py:1110-1120,1402-1420`
   - `_load_worker_meta` validates only `(cell, worker, workers)`, omitting `bundle_dir`, `episode_keys_sha256`, and `latency_static`.
   - Re-running with a different `--bundle-dir` into an existing `--out-dir` skips episodes already in `w{w}.jsonl` (from Bundle A), keeps Bundle A's `runs`/`latencies_ms`, and overwrites `meta["bundle_dir"]` with Bundle B at `:1411`—bypassing the bundle-mismatch guards in `--merge-only` (`:1751`) and `merge_eval_summary` (`:1592`).
   - **Fix**: fail closed in `_load_worker_meta` when `Path(prev["bundle_dir"]) != Path(bundle_dir)` (and check `episode_keys_sha256`).

3. **`EVAL_WORKER_STAGGER_S` defaults to `0` and cannot reliably separate 2–4 min cold loads** — `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh:608`, `spatial_v2/train_stage2.py:645,704,769-789`
   - `EVAL_WORKER_STAGGER_S` defaults to `0` (`:608`), so all 4 workers concurrently SHA-256 hash the 43 GB `model_consolidated.safetensors` (`train_stage2.py:645`), build CPU models (`:704`), load `sd` (`:769`, never `del`'d before `model.to(device)` at `:788`), and cold-compile Triton in isolated `TRITON_CACHE_DIR/w{w}` dirs (`:560-562`).
   - A fixed sleep shorter than the ~2–4 min load+warmup window still overlaps peak CPU RAM across workers (see **(c)** below).
   - **Fix**: `del sd` before `model.to(device)` in `cold_load_consolidated_bundle`, or stagger on a worker-ready marker rather than a blind `sleep`.

4. **Minor merge/resume hardening gaps** — `work_vla_libero_s2/eval_spatial_v2_libero.py:1194,1373-1377,1743-1758,1807`
   - `run_libero_cell` resume skips malformed JSONL lines (`except ValueError: continue` at `:1376`), whereas `aggregate_libero_cell` (`:1194`) raises `JSONDecodeError` (fails closed, but a truncated crash line blocks resume until manually removed).
   - Manual `--merge-only` without smoke flags on a smoke-run dir trusts `w0_meta.json`'s `expected` set and writes `complete: true` alongside `smoke_caps: {max_tasks: 0, max_episodes_per_task: 0}` (`:1807`); the launcher passes matching `"$@"` (`:629`), so only manual invocations hit this.

---

## Specific Audit Checks (a)–(d)

- **(a) `--merge-only` completeness, deduplication, empty shards, crashed workers — PASS**:
  - `aggregate_libero_cell(..., strict=True)` (`eval_spatial_v2_libero.py:1198-1246`) enforces zero duplicate `(task_id, trial)` across all `w*.jsonl`, exact worker meta set `0..W-1`, no stray `w*.jsonl`, matching `cell` and `episode_keys_sha256`, every worker's last run `completed == True`, every row inside its worker's shard, disjoint shard union equal to `expected` (`500` / `376` for full cells), and `set(keys) == expected`.
  - Empty shards (`EVAL_WORKERS > len(pairs)`) succeed cleanly: idle workers write empty `w{w}.jsonl` and `w{w}_meta.json` (`worker_pairs: []`, `completed: True`, `latencies_ms: []`), which `aggregate_libero_cell` and `pooled_latency` handle without division-by-zero or empty-percentile errors (`:94-95,1136-1146`).
  - Crashed workers either fail `wait` in the launcher (`:616-624`, skipping `--merge-only`) or fail `--merge-only` via missing `w{w}_meta.json` (`:1218`) or `completed == False` (`:1232`).
  - `nonfinite_action_chunks` fails closed at worker (`eval_spatial_v2_libero.py:395`, `libero_policy_worker.py:209-210`), client (`eval_spatial_v2_libero.py:646-649,694`), and cell merge (`:1260,1286-1288`, writing `summary.json` with the failure count before raising and before `eval_summary.json` is written).

- **(b) Startup dummy warmup isolation — PASS**:
  - `SpatialV2LiberoPolicy.warmup` (`eval_spatial_v2_libero.py:431-457`) passes explicit `gripper_vel=np.zeros(3)` (bypassing `_vel_tracker.step` at `:327-330`), uses a local `np.random.default_rng(seed)`, never touches `_chunk_buf`/`_chunk_idx`, saves/restores `(latencies_ms, action_chunks_total, nonfinite_action_chunks, _lang)` even if dummy noise hits `NonFiniteActionChunkError`, and calls `self.reset(lang)` (`:454`). Model stays in `eval()` with `use_cache=False`, and `RemoteSpatialV2LiberoPolicy.warmup` (`:697-699`) is a no-op because the worker already warmed up before `ready` (`libero_policy_worker.py:139`).

- **(c) 512 GiB host-RAM ceiling with `EVAL_WORKERS=4` — CONDITIONAL (see P1-3)**:
  - On Orchard NVMe `/tmp` with default `--dtype auto` (bf16): each worker allocates ~21.5 GiB CPU `model` (+ ~10–15 GiB runtime/H2D staging/`e_lb` client/Triton compile) and loads the 43 GB FP32 `model_consolidated.safetensors`. With zero-copy `safetensors` mmap sharing the 43 GiB page cache across workers, 4 simultaneous loads peak around **~190–230 GiB**; even if `sd` were copied into private RSS per worker, bf16 peaks around **~330–385 GiB** (under 512 GiB).
  - Risk of exceeding 512 GiB remains if (i) `--dtype fp32` is passed (~440+ GiB peak), (ii) `/tmp` were `tmpfs`, or (iii) EGL/MuJoCo host-RAM leaks accumulate across 94 sequential `OffScreenRenderEnv` recreations/worker in `plus_camera` (`eval_spatial_v2_libero.py:1427-1434`). Default `EVAL_WORKER_STAGGER_S=0` provides no staggering at all.

- **(d) `EVAL_WORKERS=1` backward compatibility & zero `/home`/`/project` writes — PASS**:
  - `orchard_vla_libero_s2_launch.sh:74,593-597` defaults `EVAL_WORKERS=1`, runs one client on `CUDA_VISIBLE_DEVICES=0` with no shard flags, shared `VLA_LOG_DIR`/`EVAL_HOME`, and unchanged `OMP_NUM_THREADS`. (Minor: hardcodes GPU `0` rather than `eval_gpu_for 0`, matching pre-#47 behavior.)
  - `summary.json` and `eval_summary.json` retain all pre-#47 keys; new fields (`action_chunks*`, `all_calls`/`post_warmup`, `eval_workers`, `w0_meta.json`) are purely additive. Only tiny `<= 5`-call smoke cells change headline `latency` count by 1 (`pooled_latency` drops `first_call_of_process` whenever `len >= 2`, vs `len > 5` in `latency_summary`).
  - Zero `/home`/`/project` writes verified across `HOME`, `VLA_LOG_DIR`, `LIBERO_CONFIG_PATH`, `CLOUDSDK_CONFIG`, `MESA_SHADER_CACHE_DIR`, `__GL_SHADER_DISK_CACHE_PATH`, `TRITON_CACHE_DIR`, `XDG_*`, `HF_HOME`, `MPLCONFIGDIR`, and `PYTHONDONTWRITEBYTECODE=1`.
