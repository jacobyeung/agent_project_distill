# Receipt: Orchard zero-tool eval smoke r3 (`vsti450,dsi,egoexo4d_2ab`, 1,655 items)

**Verdict: PASS.** Job `177299` completed `0:0`, all 4 shards passed, 1,655/1,655 items were scored, and the zero-tool guard ran with 0 tool calls. The Triton guard fix from checkpoint #33 holds on real H100 inference.

## 1. Job
- **Job:** `177299` (`a15_s3_evsmk3`, partition `advanced`, node `orchard-community-3`). Submitted once at 2026-11-29T17:53:12Z after a clean dry run.
- **Timing:** started 17:55:23Z, ended 18:07:39Z.
- **`sacct`:** `COMPLETED 0:0`, elapsed `00:12:16`.
- **MaxRSS:** 210,598,164 KiB = **200.8 GiB of 512 GiB** (batch step).
- **Untouched:** preempt jobs `174491` and `174492`. Stage-2 was not launched. No retries.

## 2. Integrity
- **Bundle:** SHA-256 `feaddb509d29f6ce4302e6cfb5296c2d315fdd48da7eaf2822ac2c6a5c8905a1`. The merged receipt and all 4 shard receipts match it.
  - Parent bundle: `fef99b59...`.
  - `gated_deltanet_fp32` is `72/72`, `stage3_qa_sft`, `tiny=false`.
- **Shards:** 4/4 receipts present, item counts 414/414/414/413. All share `full_item_set_sha256` `64b851af...`. `merged_preds.jsonl` has 1,655 rows plus a header.
- **Zero-tool:** every shard reports `runtime_guard=True`, `tool_calls=0` and `tool_markers_found=0`. The bundle reports `external_tool_calls_at_inference=false`.
  - `toolchain_calls` are not logged. `eval_7bench_qa.py:128,168` collects them in the guard, but no receipt writes the field out, so the count of allowlisted Triton compiler calls is unknown.

## 3. Coverage and smoke scores (diagnostic only)

| Benchmark | n (eval/raw) | Official % | Micro % |
|---|---:|---:|---:|
| vsti450 | 450/450 | 54.09 | 54.09 |
| dsi | 1000/1000 | 40.87 | 38.80 |
| egoexo4d_2ab | 205/205 | 22.57 | 23.17 |

- Total: **1,655/1,655** items. 0 were excluded by lineage.
- `egoexo4d_2ab` scores 22.6% overall, and its weakest category, 2B-1, scores 3.2% (n=25). Per-category tables are in `merged_tables.md`.

## 4. Throughput (H100, `bf16`)
- **Settings:** `DTYPE` defaults to `bf16` (`orchard_eval_qa_launch.sh:52`) and was not overridden. `num_views=16`, `MAX_NEW_TOKENS=32`.
- **Per-item latency:** p50 **592 ms**, p95 **1,027 ms** (merged).
- **Shard elapsed time:** 370 to 397 s per shard, which works out to **~1.09 items/s per GPU** and **~4.37 items/s** across all 4 GPUs.
  - The receipts do not say whether `elapsed_sec` includes model load.
- **End to end:** 10 min 6 s from the first shard launch (17:57:26Z) to the merged receipt upload (18:07:32Z).

## 5. GCS artifacts (verified by `storage ls`)
- `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/s3_smoke10_eval_vsti_dsi_ego_r3/`:
  - `merged_receipt.json` (4,299 B)
  - `merged_tables.md` (1,150 B)
  - `eval7_receipts_s3_smoke10_eval_vsti_dsi_ego_r3.tar` (1,351,680 B)
- `gs://cmu-gpucloud-jjyeung/orchard_live_logs/s3_smoke10_eval_vsti_dsi_ego_r3/`:
  - `job_177299.{out,err}`
  - `job_177299_shard_logs.tar` (10,240 B)

## Local copies
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/eval_qa_smoke_r3/` holds:
- `merged_receipt.json` and `merged_tables.md`
- `job_177299.*`
- `shard_logs/`, extracted from the live-log shard tar
- `receipts_tar/`, holding the receipts tar and the extracted `out/` receipts and preds
- `poll.log`
