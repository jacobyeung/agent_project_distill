# Lane: `spatial_v2_v11/repro_eval_qa_177264` — CPU Read-Only Repro of Orchard `JOB 177264` Failure

## Context
Orchard `JOB 177264` (`orchard_eval_qa_launch.sh`, `BENCHMARKS=vsti450,dsi`, `DTYPE=bf16`, `s3_v11_smoke10` bundle with `AuxSlotReadout`, `torch==2.6.0+cu124`, `transformers==5.3.0`) staged the 43 GB bundle + `vsibench_videos.tar` + `dsi_bench_videos.tar`, verified SHA-256, and started all 4 shards (`MaxDiskRead=275 GB`, `MaxRSS=218.7/512 GiB`), then exited `FAILED 1:0` at `05m06s` before writing any GCS receipts (logs lost because Slurm private `/tmp` broke the live-log mirror).

## Exact Task (Read-Only on All Repo Code — Write ONLY 1 Diagnosis Report)
1. **Inspect `spatial_v2/eval_7bench_qa.py`, `spatial_v2/stage3_data.py`, and `spatial_v2/stage2_model.py` (`generate_zero_tool`) AND run a tiny CPU reproduction on `trinity-2-28.ib` under BOTH `p1cpu` (`5.12.1`) AND `PYTHONPATH=/scratch/jjyeung/pydeps/tf530` (`transformers==5.3.0`):**
   - Build a tiny synthetic Stage-3 bundle (with `use_aux_slot_readout=True`, `freeze_qwen_vision=True`, `da3_metric_exported=False`, `72` FP32 GDN or tiny equivalent) in `/tmp/repro_177264_bundle/`.
   - Exercise the EXACT `orchard_eval_qa_launch.sh` command path:
     - `eval_7bench_qa.py run --bundle-dir ... --benchmarks vsti450,dsi --dtype bf16 --input-builder spatial_v2.stage3_data:build_zero_tool_eval_inputs --max-items 2 ...` (using real items from `trinity-2-18:/scratch/jjyeung/stage3_eval_assets/{vsti450,dsi}.jsonl` or synthetic media + real `dsi_scene_to_relpath.json`).
   - Also check `resolve_eval_media` specifically against how `vsibench_videos.tar` and `dsi_bench_videos.tar` unpack under `${MEDIA_DIR}`! (Check the exact top-level directory names inside `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/dsi_upload.log` or `receipt_stage*` or `orchard_eval_qa_launch.sh` lines 255-272!)
   - Also inspect `spatial_v2/train_stage2.py:778-784` (`cold_load_consolidated_bundle` with `dtype=torch.bfloat16` truncating FP32 GDN tensors before `enforce_gated_deltanet_fp32()`, AND check whether `dtype_manifest` / `bf16` matmul fails inside `generate_zero_tool()` or `vision` or `ArmC` or `QMG` or `SE(3)` slots!).
2. **Write exact root-cause diagnosis** (exact traceback(s), exact `file:line`, and exact minimal fix list) to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/diag_eval_qa_177264.md` and report back in `<= 12` lines.

## Hard Constraints
- **DO NOT edit ANY file inside `spatial_v2/`, `work_vla_libero_s2/`, or `work_nav_e2e_vla/`** (another read-only audit lane is actively reading those files!).
- **DO NOT touch GPUs on `trinity-2-28` (`CUDA_VISIBLE_DEVICES=""` CPU only!).**
- **ZERO file deletions (`rm`, `rmdir`, `unlink`, etc.), ZERO Git commands, ZERO Orchard/Slurm submissions.**
