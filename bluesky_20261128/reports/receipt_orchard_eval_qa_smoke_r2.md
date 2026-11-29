# Receipt: Orchard zero-tool eval smoke r2 (`s3_smoke10_eval_vsti_dsi_r2`), FAILED

- **Job:** `177289` (`a15_s3_evsmk2`, `advanced`, `orchard-community-3`). Submitted once at 2026-11-29T17:18:34Z and started at 17:20:44Z. `sacct` shows `FAILED 1:0` after `00:05:58`, with MaxRSS 200.4 GiB of 512 GiB. Not retried.
- **Untouched:** preempt jobs `174491` and `174492`. Stage-2 was not launched.

## Root cause
All 4 shards failed on their first item with the same error, so 0 items were scored. In `eval_7bench_qa.py:702`, `generate()` wraps `model.generate_zero_tool` in `NoExternalCallsGuard`. The first GatedDeltaNet `linear_attn` forward calls `fla.modules.fused_norm_gate.layer_norm_gated_fwd`. That call starts the Triton autotuner, which JIT-compiles the kernel. Triton's NVIDIA backend then runs `get_ptxas_version()`, which calls `subprocess.check_output([ptxas, "--version"])`. The guard's `_popen_block` (`eval_7bench_qa.py:140`) raises `ZeroToolViolation("External subprocess spawned during zero-tool generation")`. The launcher then exits with `FATAL: At least one shard failed; refusing to merge or upload`.

This is a **false positive**: the guard caught the compiler toolchain, not the model calling a tool. The CPU pytests (121/121) never run Triton kernels on a GPU, so they could not catch it.

## Fix options (not applied; this lane makes no code edits)
1. Allowlist Popen calls whose `argv[0]` resolves into `triton/backends/nvidia/bin/` (`ptxas`, `cuobjdump`, `nvdisasm`) and log them as `toolchain:` entries rather than violations. This holds even when a new input shape triggers a fresh compile mid-run. **Recommended.**
2. Also run one warmup `generate_zero_tool` before the guard is active, so most kernels compile and autotune outside it. Used alone, this fails if a later input shape triggers a new autotune or compile.
3. Add a GPU test that runs one real item with `runtime_guard=True`, so this failure shows up before a full smoke run.

## Live-log mirror (the new `/proc/${ORCH_MAIN_PID}/fd` path): VERIFIED
`gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_smoke10_eval_vsti_dsi_r2/` received logs while the job ran:
- `job_177289.out` and `job_177289.err` appeared 60 s into the run and grew each minute (err: 2503 → 4222 → 8175 → 20096 B).
- `job_177289_shard_logs.tar` (40960 B) was uploaded on exit.
- `gs://.../eval7/s3_smoke10_eval_vsti_dsi_r2/fail_logs/job_177289_shard_logs.tar` was also uploaded, as designed.

## Stages that passed before the failure
- Preflight OK: torch 2.6.0+cu124, transformers 5.3.0, decoders av/cv2/decord.
- Code tar and sealed bundle staged (bundle at 1.6 GiB/s). The SHA-256 gate passed; it is fail-closed, so a mismatch would have stopped the job.
- Media tars `vsibench_videos.tar`, `dsi_frames.tar` and `dsi_bench_videos.tar` all checksummed OK.
- 4/4 shards launched on GPUs 0–3 between 17:22:53Z and 17:23:38Z.

## Not produced
There is no `merged_receipt.json`, no `merged_tables.md`, no `eval7_receipts_*.tar`, no scores and no throughput numbers.

## Local copies
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/eval_qa_smoke_r2/` holds `job_177289.{out,err}`, `job_177289_shard_logs.tar`, the extracted `shard_logs/logs/shard{0..3}.log` and `poll.log`.
