# Brief: Add 4-GPU Parallel LIBERO Evaluation (`EVAL_WORKERS`) + Pooled Latency & Finite-Action Telemetry to `work_vla_libero_s2/`

## Context
Stage-4a MuJoCo closed-loop smoke `ms4` (`JOB 177439`, `receipt_orchard_vla_libero_eval_smoke_ms4.md`) passed end-to-end on real Orchard H100 (`e_lb` client + `e_sv` policy worker, both `LIBERO-master` and `LIBERO-plus-main`). It highlighted three small improvements worth building ahead of the full 876-episode (`500` Spatial + `376` `+Cam`) Stage-4a evaluation:
1. **4-GPU parallel eval (`EVAL_WORKERS`):** At ~20 s/ep on 1 GPU, 876 episodes take ~4.9 h sequentially, whereas `eval_spatial_v2_libero.py` already has `--workers` / `--worker` sharding (`pairs[worker::workers]`). Running `EVAL_WORKERS=4` (one client+worker pair pinned to `CUDA_VISIBLE_DEVICES=0..3` per cell, then aggregating `w0..w3.jsonl` cleanly!) cuts full 876-ep Stage-4a eval from ~4.9 h to **~1.2 hours**!
2. **Pooled top-level `latency` + warmup-excluded steady-state telemetry (`eval_spatial_v2_libero.py`):** In `ms4`, top-level `eval_summary.json["latency"]` only repeated the last cell instead of pooling across cells, AND single-episode cold Triton JIT warmup (step 1: `228 ms`) skewed 27-step p95 to `152.3/155.7 ms`. Pool all cell latencies accurately into top-level `latency` (keeping `latency_by_cell` unchanged!) AND run 1 untimed dummy warmup forward on worker startup (or record both `all_steps` and `post_warmup` p50/p95 ms) so steady-state batch-1 latency is cleanly measured!
3. **Action-chunk finiteness telemetry (`eval_spatial_v2_libero.py` / `libero_policy_worker.py`):** Record `nonfinite_action_chunks` (must be `0`; fail closed or flag if any NaN/Inf action chunk is ever produced!) in per-cell `summary.json` and `eval_summary.json`.

## Constraints (STRICT)
- **NO file deletions** (`rm`, `rmdir`, `unlink`, `os.remove`, `shutil.rmtree`, `git clean`, etc. are strictly banned).
- **NO Git commands** (orchestrator is sole Git owner).
- **NO Slurm submissions, NO GPU usage** (CPU-only dual-env tests on `trinity-2-28` `p1cpu` 5.12.1 and `tf530` 5.3.0).
- All GCS commands MUST use `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
- NEVER pipe `2>&1` into `zstd` or `tar`. Always verify with `zstd -dc | tar -tf -` + re-download `sha256sum -c`.

## Exact Requirements
1. **`/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/eval_spatial_v2_libero.py` (+ `libero_policy_worker.py`):**
   - Add `--merge-only` (or aggregate helper) so when `EVAL_WORKERS > 1`, workers `0..W-1` write disjoint `w{0..W-1}.jsonl` (and per-worker latency stats `w{i}_meta.json`) without racing on `summary.json` / `eval_summary.json`, and then a single deterministic merge step aggregates ALL `w*.jsonl` + latency arrays into canonical `summary.json` and `eval_summary.json` (preserving `paired_cam_drop_pp`, exact `episodes` count `== 500` / `376`, and zero duplicate `(task_id, trial)` rows!).
   - Fix top-level `eval_summary.json["latency"]` in `merge_eval_summary` so it accurately pools across all cells (mean/p50/p95/p99 from pooled latencies or weighted/merged raw samples, clearly noting exact pooling!) rather than overwriting with only the last cell.
   - Add `nonfinite_action_chunks` counter (verifying `np.isfinite(chunk).all()` on every predicted chunk; raising `RuntimeError` if non-finite or counting & failing closed) in per-cell `summary.json` and `eval_summary.json`.
   - Keep `EVAL_WORKERS=1` single-process behavior 100% backward-compatible!
2. **`/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`:**
   - Add `EVAL_WORKERS="${EVAL_WORKERS:-1}"` (validate positive integer `>= 1`; when `EVAL_WORKERS > 1`, launch `EVAL_WORKERS` background processes per cell with `CUDA_VISIBLE_DEVICES=${w}` and `--workers "${EVAL_WORKERS}" --worker "${w}" --no-merge`, wait on all PIDs failing closed if ANY worker exits non-zero, then run the single `--merge-only` pass for that cell to produce canonical `summary.json` and merged `eval_summary.json`!).
   - Keep `EVAL_WORKERS=1` default for 1-ep smokes (`EVAL_MAX_TASKS=1`) and full backward compatibility; full 876-ep runs simply pass `EVAL_WORKERS=4`!
   - Ensure each parallel worker gets its own `VLA_LOG_DIR="${WORK_ROOT}/logs/w${w}"` and `HOME="${EVAL_HOME}/w${w}"` so parallel robosuite/MuJoCo processes never contend on `robosuite.log` or GL cache locks!
3. **Tests (`work_vla_libero_s2/test_vla_libero_s2.py`):**
   - Add targeted unit tests covering:
     1. Multi-worker `--workers 2 --worker 0/1 --no-merge` + `--merge-only` produces exact union of episodes (`0` duplicates), pooled top-level `latency` across two cells, and `nonfinite_action_chunks == 0` (plus fail-closed test when a chunk contains NaN).
     2. Launcher dry-run with `EVAL_WORKERS=2` launches `CUDA_VISIBLE_DEVICES=0` and `CUDA_VISIBLE_DEVICES=1` with isolated `VLA_LOG_DIR`/`HOME`, fails closed if worker 1 exits non-zero, and runs `--merge-only` after both succeed.
   - Run `bash -n` + full `test_vla_libero_s2.py` in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0) on `trinity-2-28` (CPU-only, fresh temp copy).
4. **Tarball Repack & Receipt:**
   - Backup previous GCS tar as `.prev_eval4w`, upload, and verify (`zstd -dc | tar -tf -` + re-download `sha256sum -c`) `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst` (+ `.sha256`).
   - Write concise receipt `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_build_libero_4gpu_eval.md` with exact dual-env pass counts and new sha256.
