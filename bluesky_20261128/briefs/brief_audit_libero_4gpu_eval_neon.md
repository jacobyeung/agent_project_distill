# Independent Cross-Check Audit #4 (Checkpoint #47): 4-GPU Parallel LIBERO Evaluation (`EVAL_WORKERS`), Warmup & Pooled Latency, and `nonfinite_action_chunks`

## Scope & Output
Review Checkpoint #47 (`work_vla_libero_s2/`) in `/scratch/jjyeung/repo_distill_push` skeptically and adversarially. Report verified P0 (crash, race condition, episode drop/duplication, scientific invalidity, host-RAM OOM, or zero-/project-write violation) and P1 (material edge case or reproducibility risk) findings with exact `file:line` citations, plus a `PASS` / `CONDITIONAL` / `FAIL` verdict. Keep the report under 90 lines.

## Exact Files to Audit
- `/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/eval_spatial_v2_libero.py` (`--workers`, `--worker`, `--no-merge`, `--merge-only`, `w{i}_meta.json`, pooled top-level `latency`, `all_calls` vs post-warmup latency, `nonfinite_action_chunks` fail-closed check, exact `500`/`376` completeness & deduplication checks)
- `/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/libero_policy_worker.py` (startup untimed dummy warmup forward, `nonfinite_action_chunks` check, IPC protocol)
- `/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/orchard_vla_libero_s2_launch.sh` (`EVAL_WORKERS`, `EVAL_WORKER_STAGGER_S`, per-worker `CUDA_VISIBLE_DEVICES`, `VLA_LOG_DIR`, `HOME`, GL/Triton caches, `OMP_NUM_THREADS`, fail-closed worker wait + cleanup, `--merge-only` invocation, zero `/home`/`/project` writes).
- Check specifically: (a) Could `--merge-only` drop or double-count episodes, fail on `EVAL_WORKERS > len(pairs)` (empty worker shard), or silently miss a crashed worker? (b) Could startup dummy warmup pollute `AdjacentFrameVelocityTracker`, chunk buffer, or `latencies_ms`? (c) Could `EVAL_WORKERS=4` still exceed 512 GiB host RAM even with `EVAL_WORKER_STAGGER_S`? (d) Is `EVAL_WORKERS=1` 100% backward-compatible?
