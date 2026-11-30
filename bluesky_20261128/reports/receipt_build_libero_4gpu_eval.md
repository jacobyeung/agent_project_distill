# Receipt: 4-GPU parallel LIBERO eval (`EVAL_WORKERS`), pooled latency and finite-action telemetry, 2026-11-29

**Verdict:** built, tested and uploaded. `test_vla_libero_s2.py` passes **27/27 in p1cpu** (transformers 5.12.1) and **27/27 in tf530** (transformers 5.3.0) on trinity-2-28 (CPU only, torch 2.11.0+cpu, fresh tree). `bash -n` returns rc 0. The 3 new or extended tests fail on the old code for the intended reasons. No Git, Slurm, GPU or deletion.

**New GCS sha256: `196d64acdd13741060cd9f8db3ca37b78d8b1a76fef40ef963a21f4b6fc4bd45`** (89,452 B)
`gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst` (+ `.sha256`). The previous object (`4ed8c67a…`, the ms4 code) is kept as `.prev_eval4w` and `.sha256.prev_eval4w`.

## Use
Full Stage-4a eval: add `EVAL_WORKERS=4` and request 4 GPUs (`--gpus-per-node=4`). Smokes keep the default `EVAL_WORKERS=1`, which runs the same single-process calls as before (no new flags, GPU 0, shared `logs/` and `fake_home/`).

## 1. `eval_spatial_v2_libero.py` and `libero_policy_worker.py`
- **Shards.** `--workers W --worker w --no-merge` runs `pairs[w::W]`. It writes only `w{w}.jsonl` and `w{w}_meta.json`, and never writes `summary.json` or `eval_summary.json`. The meta holds:
  - the shard's pairs, the binding, the bundle, the FP32 receipt and the runtime;
  - one record per run (resume appends a run), with raw per-call latencies, IPC round-trips, `first_call_of_process`, the warmup receipt, `action_chunks`, `nonfinite_action_chunks`, `completed` and `error`.
- **`--merge-only`.** Loads no policy and imports nothing from LIBERO. It runs a strict `aggregate_libero_cell` and fails closed unless all of these hold:
  - there are metas for exactly workers `0..W-1`, all from one sharding;
  - each worker's last run completed;
  - every worker's rows fall inside its own shard;
  - the shards are disjoint and together equal the planned set;
  - the rows cover the planned set exactly (`episodes == 500` / `376` for full cells);
  - there are 0 duplicate `(task_id, trial)` rows;
  - the bundle matches.

  It then writes `summary.json` and merges into `eval_summary.json`, keeping `paired_cam_drop_pp` and the Holm comparison.
- **Pooled latency.**
  - Per-cell `latency` and `latency_by_cell[k]` pool the raw samples of that cell's workers.
  - Top-level `latency` pools the raw samples of every cell's `w*_meta.json` in `--out-dir`. It no longer repeats the last cell. It lists the pooled cells in `cells_pooled` and the method in `pooling` (exact percentiles over the concatenated samples).
  - The headline `count/mean/p50/p95/p99` is `post_warmup`: each process's first timed call is dropped. `all_calls` is also reported, and the IPC figures are reported the same way.
- **Warmup.** `--warmup-calls` (default 1) runs one untimed dummy forward with rollout shapes before the worker reports `ready`. The worker passes the flag on, and in-process runs call `policy.warmup`. The latency list, the counters and the replan state are restored afterwards, and `ready["warmup"]` records the call.
- **`nonfinite_action_chunks`.**
  - `np.isfinite` is checked on every predicted chunk: in-process, inside the worker, and on the client after the reply.
  - A NaN or Inf chunk raises `NonFiniteActionChunkError` before the chunk is stepped. The worker reply carries a `nonfinite_action_chunk` flag, so the client counts the chunk too.
  - The meta records the count, and the aggregate fails closed whenever the count is above 0 (after writing a summary with `action_chunks_all_finite=false`).
  - `summary.json` and `eval_summary.json` report `action_chunks`, `nonfinite_action_chunks` and `action_chunks_all_finite`.
- **Single-process path.** The default path still writes `w0.jsonl`, the cell `summary.json` and the merged `eval_summary.json`. Every existing key is kept, and the new fields are added.

## 2. `orchard_vla_libero_s2_launch.sh`
- **Validation.** `EVAL_WORKERS="${EVAL_WORKERS:-1}"` must be a positive integer, checked right after `fatal()` is defined; anything else fails closed. With W > 1, the GPU count must reach W: the launcher checks the inherited `CUDA_VISIBLE_DEVICES` list, or `nvidia-smi -L` when that list is empty.
- **Per cell with W > 1.**
  - The launcher starts W background clients with `--workers W --worker w --no-merge`. Their stdout and stderr carry a `[w<w>]` prefix.
  - Worker w gets `CUDA_VISIBLE_DEVICES` = the w-th allocated GPU (= w under Slurm cgroups), `VLA_LOG_DIR=${WORK_ROOT}/logs/w<w>` and `HOME=${EVAL_HOME}/w<w>`.
  - Each worker also gets its own Mesa, NV GL and Triton cache dirs, and `OMP_NUM_THREADS = cpus / (2W)` (4 for 32 CPUs and W=4).
  - The launcher polls the PIDs. If any worker exits non-zero, it sends TERM to the rest, fails, and skips the merge, the later cells and the upload.
  - After all W workers exit 0, the launcher runs one `--merge-only` pass with no GPU.
- **Optional knobs.** `EVAL_WORKER_STAGGER_S` (default 0), `EVAL_GPUS`, `EVAL_WORKER_OMP_THREADS` and `EVAL_SKIP_GPU_COUNT_CHECK`.

## 3. Tests (trinity-2-28, `/scratch/jjyeung/build_libero_4gpu_eval_20261129/`, driver `run_tests.sh`, final logs `run2/`)
- **`test_eval_workers_no_merge_then_merge_only_union_pooled_latency_and_nonfinite_fail_closed`** uses an in-process fake LIBERO-master and LIBERO-plus-main, plus a stub policy that uses the real replan and warmup code.
  - Two shards per cell write no summaries. A merge with only `w0` present fails closed.
  - The merge produces the exact union of 6 and 5 episodes with 0 duplicates and `complete=true`.
  - The top-level `latency` equals exact percentiles over both cells' pooled samples; it is not the last cell's block.
  - A cold 400 ms call shows up only in `all_calls`, and the startup warmup absorbs it.
  - A duplicated row fails the merge. A NaN chunk raises, is recorded in the meta, and blocks both the strict merge and the lenient aggregate.
  - The remote client counts NaN chunks both from a reply and from a worker error.
  - `EVAL_WORKERS=1` still works as before.
- **`test_orchard_launcher_eval_workers_parallel_isolated_fail_closed_then_merge_only`** (launcher dry run):
  - `EVAL_WORKERS=2` makes 6 calls (2 cells × (2 workers + 1 merge)).
  - The workers get `CUDA_VISIBLE_DEVICES=0` and `=1` with their own `logs/w<w>`, `fake_home/w<w>`, caches and `OMP=8`.
  - Each `--merge-only` runs only after both of that cell's workers exit 0 (worker 0 is the slow one).
  - A Slurm list `4,6` maps to the workers. Too few GPUs and `EVAL_WORKERS` = 0, abc or -1 all fail closed.
  - If worker 1 exits 7, the launcher stops worker 0 within seconds, runs no merge and no second cell, and uploads nothing.
  - Default W=1 makes the unchanged 2 calls.
- **Extended:** `test_libero_policy_worker_subprocess_roundtrip_matches_in_process` now asserts the worker's one untimed warmup, and the remote and in-process chunks are still bit-identical.

| check | result |
|---|---|
| `bash -n` launcher | rc 0 |
| old code + new tests (`tree_old`) | 3 failed, as intended: old launcher made 2 calls instead of 6; `KeyError: 'warmup'`; no shard API |
| p1cpu, transformers 5.12.1 (run2, final files) | 27 passed (89 s) |
| tf530, transformers 5.3.0 (run2, final files) | 27 passed (84 s) |
| run1 (before the OMP and stagger additions) | 27 / 27 in both envs |

The run2 tree is md5-identical to the 2-18 working tree:

| file | md5 |
|---|---|
| eval | `96d89aec…` |
| worker | `10cf483c…` |
| launcher | `19ebbb67…` |
| test | `fb960e36…` |

## 4. Repack and upload (`/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/eval4w_work/`)
- **Base:** the live object `4ed8c67a…`, which passed `sha256sum -c`.
- **Repack:** `repack.py` keeps the same 7 `work_vla_libero_s2/*` members in the same order and modes. It refreshes the eval script, worker, launcher and test; the other 3 members are byte-identical to the repo. All 7 extracted members `cmp`-match the repo.
- **Verification after re-download (`redl/`):** `sha256sum -c` OK, `zstd -dc | tar -tf -` rc 0 0, the member list matches the base tar, and the bytes are identical to the local tar. No `2>&1` was piped into `zstd` or `tar`.
- **Pre-edit copies:** `/scratch/jjyeung/repo_distill_push/bak_vla_libero_s2_pre_eval4w_20261129/`.

## Risks for the first 4-GPU run
- **Host RAM.** ms4 peaked at 82.9 GiB MaxRSS with 1 worker. Four workers loading at once could reach about 330 GiB of 512 GiB. If RSS turns out tight, set `EVAL_WORKER_STAGGER_S`.
- **Sticky NaN.** A run that recorded a non-finite chunk keeps failing the merge for that `--out-dir`, by design. Rerun into a fresh `--out-dir`.
- **No real-sim test yet.** The parallel path has not yet run on real MuJoCo or GPUs; this receipt rests on the CPU tests.
