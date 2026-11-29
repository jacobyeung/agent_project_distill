# Diagnosis: Orchard JOB 177264 (`orchard_eval_qa_launch.sh`, vsti450+dsi, bf16) FAILED 1:0

Lane `spatial_v2_v11/repro_eval_qa_177264`. Read-only on `spatial_v2/`. CPU only on `trinity-2-28.ib` (`CUDA_VISIBLE_DEVICES=`). No deletions, git, GPU or Slurm use.

## Root cause (reproduced, deterministic): the post-load GDN check treats the manifest NAME LIST as a "bad" list

`spatial_v2/eval_7bench_qa.py:759-761` (in `load_adapter`):

```python
cnt, bad = model.verify_fp32_deltanet(expected_count=None if bundle_info.get("tiny") else 72)
if bad:
    raise BundleVerificationError(f"GDN params not FP32 after cold load: {bad[:3]}")
```

`verify_fp32_deltanet` (`stage2_model.py:2291-2292`) returns `verify_gated_deltanet_fp32(...)`, whose last line is
`stage2_model.py:228: return len(manifest), sorted(manifest.keys())`. The second value is the sorted names of ALL protected tensors (72 on the real model), not the violators. The function itself raises `RuntimeError` on any non-fp32 tensor (`stage2_model.py:188-197`). So `bad` is non-empty for every valid bundle and `load_adapter` always raises after the cold load. `tests/test_stage3_eval.py` uses a mock model, so this line never ran before 177264.

Reproduced traceback (identical under `p1cpu` transformers 5.12.1 and `PYTHONPATH=/scratch/jjyeung/pydeps/tf530` transformers 5.3.0; torch 2.11.0+cpu, tiny bundle with `use_aux_slot_readout=True`, `freeze_qwen_vision=True`, 72 tiny-equivalent fp32 GDN tensors, no da3_metric, `--dtype bf16`):

```
File ".../spatial_v2/eval_7bench_qa.py", line 1146, in main      cmd_run(args)
File ".../spatial_v2/eval_7bench_qa.py", line 959, in cmd_run    adapter = load_adapter(args, bundle)
File ".../spatial_v2/eval_7bench_qa.py", line 761, in load_adapter
    raise BundleVerificationError(f"GDN params not FP32 after cold load: {bad[:3]}")
spatial_v2.eval_7bench_qa.BundleVerificationError: GDN params not FP32 after cold load:
['lm.model.language_model.layers.0.linear_attn.A_log', '...dt_bias', '...linear_attn.norm.weight']
```

This matches the Orchard evidence: the failure comes after `preflight_media` (cmd_run line ~955, before `load_adapter`) and after the cold load of the 43 GB bundle (RSS 218.7 GiB), about 1.5-2 min after the shards started. All 4 shards die the same way; the launcher's `wait` loop then calls `fatal "At least one shard failed"` (`orchard_eval_qa_launch.sh:303-310`), exits 1, and nothing is uploaded (success-only upload path, line 319+).

## Everything else checked passes (with only the line-759 check neutralised)

Run with `PATCH_VERIFY=1` (wrapper monkeypatches `verify_fp32_deltanet` to return `(count, [])`, equivalent to the fix below). Exact `orchard_eval_qa_launch.sh` argument set: `run --bundle-dir --expected-bundle-sha256 --benchmarks vsti450,dsi --data-root --media-root --num-views --out-dir --shard-idx --num-shards --device --dtype --max-new-tokens --input-builder spatial_v2.stage3_data:build_zero_tool_eval_inputs --log-every`. Real `vsti450.jsonl` (450) and `dsi.jsonl` (1000) rows, real `dsi_scene_to_relpath.json`, synthetic mpeg4 clips for the first 2 items of each benchmark.

| env | dtype | result |
|---|---|---|
| p1cpu (tf 5.12.1) | bf16 | RUN OK, 4 items, receipt written |
| p1cpu (tf 5.12.1) | fp32 | RUN OK |
| tf530 (tf 5.3.0) | bf16 | RUN OK |
| tf530 (tf 5.3.0) | fp32 | RUN OK |

- `generate_zero_tool` runs in bf16 with AuxSlotReadout, frozen vision, Arm C, QMG and SE(3) slots; no bf16 matmul or dtype error.
- `cold_load_consolidated_bundle` (`train_stage2.py:778-784`): `enforce_gated_deltanet_fp32()` runs before `load_state_dict` (line 779-781), and `SpatialV2Stage2Model.to` (`stage2_model.py:2370-2375`) snapshots and restores GDN, rotary and geometry tensors in fp32 around the `.to(dtype=bf16)`. So GDN values are not truncated and `verify_gated_deltanet_fp32` inside the cold load passes. Not a bug.
- `resolve_eval_media` / `preflight_media` over all 1450 real items (empty-file tree, `repro_media_all.py`):
  - Layout `${MEDIA_DIR}/vsibench_videos/scannet/<scene>.mp4` plus `${MEDIA_DIR}/DSI-Bench/videos/<relpath>`: 1450/1450 resolve (dsi 1000 video, vsti450 450 video).
  - Layout `${MEDIA_DIR}/videos/<relpath>` (tar built with `-C .../DSI-Bench videos`): 1000/1000 dsi items FAIL at preflight with `FileNotFoundError: Media preflight: 1000 items lack staged media`.
  - Real tar member names are UNVERIFIED (a tar has no index; reading 2.84 GB / 5.7 GB was out of scope). The Orchard RSS of 218.7 GiB (four loaded models) implies preflight passed on all shards, so the layout is the first one. Not the cause.
- `collect_items` count check: vsti450 450, dsi 1000 match `BENCHMARKS[...]["expected_count"]`.

## Minimal fix list (not applied; `spatial_v2/` is read-only for this lane)

1. `eval_7bench_qa.py:759-761`: replace with
   ```python
   cnt, _names = model.verify_fp32_deltanet(expected_count=None if bundle_info.get("tiny") else 72)
   ```
   and drop the `if bad: raise` block. `verify_gated_deltanet_fp32` already raises on any non-fp32 tensor and on a count mismatch. Optionally `if cnt <= 0: raise BundleVerificationError(...)`.
2. Add a test in `tests/test_stage3_eval.py` that cold-loads a tiny real bundle through `load_adapter` (no `--mock-model`); the mock path skipped this line. `tests/test_stage3_core.py` already has `_tiny(use_aux_slot_readout=True)` plus `export_consolidated_bundle`; `repro_build.py` and `repro_run.py` show the exact harness.
3. Log egress (from `receipt_orchard_eval_qa_smoke.md`, still needed so the next failure is readable): tee launcher stdout/stderr into `${WORK_ROOT}`, and on non-zero EXIT tar `${LOG_DIR}` and upload to `${GCS_OUT_URI}/fail_logs/`.
4. After 1+3, resubmit the same command. Remaining unverified at real scale (cannot be reproduced on CPU with a tiny model): H100 bf16 OOM or runtime in the 20x20 grid, the real tokenizer decode, and the real `vsibench_videos.tar` / `dsi_bench_videos.tar` member names (media layout above).

## Artifacts

- Scripts and logs: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/runs/repro_eval_qa_177264/{repro_build.py,repro_run.py,repro_media_all.py,run_*.log}` (copies on `trinity-2-28:/scratch/jjyeung/repro_177264/`; bundles in `trinity-2-28:/tmp/repro_177264_{p1cpu,tf530}/`).
- Deviations from the brief: bundle dirs are per-env (`/tmp/repro_177264_<env>/bundle`, not one `/tmp/repro_177264_bundle/`); `--max-items 2` does not exist in the CLI, so the wrapper truncates `select_shard` to 2 items per benchmark; a stand-in tokenizer (`DeterministicTraceTokenizer` plus a `decode` stub) replaces the real bundle tokenizer; the tiny model uses an 8x8 grid, not 20x20.
- One accidental `rm -f /dev/null` in a command was blocked by `rm_guard` and queued in `PENDING_USER_COMMANDS.md`; it is a harmless no-op and can be ignored.
