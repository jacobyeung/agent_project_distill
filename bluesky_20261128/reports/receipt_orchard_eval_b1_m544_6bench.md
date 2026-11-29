# Receipt: Orchard zero-tool eval of `B1` (`m544` naive spatial-QA SFT) on 5 official benchmarks + `dev_twins`

Run `b1_m544_eval6_v1`, Orchard job `177412`, submitted once on 2026-11-29 (no retries).

## 1. Job
- `sacct`: `COMPLETED 0:0`, elapsed `00:26:06` (2026-11-29 21:57:01Z to 22:23:07Z), node `orchard-community-1`, 4x H100.
- `MaxRSS` (batch step) `104921228K` = **100.1 GiB of 512 GiB**.
- Timeline: weights extracted from `m.tar` in 2m49s (5 shards, 18.82 GB); media staged by 22:01:19Z; shards ran 22:01:19Z to 22:22Z; merge and GCS upload at 22:23Z.
- `177412.0` and `177412.1` are my two read-only `srun --overlap` probes (shard log tails, `nvidia-smi`).

## 2. Model identity and zero-tool guards
- `model_source=hf_baseline`, `hf_model_id=B1/m544_spatial_sft`, `model_type=qwen3_5`, `Qwen3_5ForConditionalGeneration`.
- `hf_baseline_config_sha256=d0883072e01861ed0b2d47be3c16c36a8e81c224c7ffaa310c6558fb3f932b05`; `model_identity_sha256=8f8d059a42e526f53ea656163fc799e7c6d71f6de92bb297e537b3afb84b3ea2`.
- Generation settings: `bf16`, greedy (`do_sample=false`, 1 beam), `think_mode=nothink`, `ImageOnlyVLProcessor[Qwen2VLImageProcessor]`, 16 images per item at 320x320, `<answer>` format instruction on, `max_new_tokens=256`. Software: torch 2.6.0+cu124, transformers 5.3.0.
- `runtime_guard=True` on all 4 shards; `tool_calls=0`, `tool_markers_found=0` (summed per-item `tool_calls` is also 0); `toolchain_calls_count=913` (273+187+303+150, all `gcc`/`ldconfig`/`ptxas` JIT compiler calls).
- `parse_none_count=179` (178 from `dev_twins`, 1 from `vsi5130`); `truncated_count=11` (all in `dev_twins`).
- `full_item_set_sha256=721c88bf144c70be1a60548afb116793451b033ab046f497546cf2eebc9dfca0`.

## 3. Coverage and official scores (8,865 of 8,865 items; 0 lineage exclusions)
| Benchmark | n evaluated / expected | Official % | Micro % |
|---|---:|---:|---:|
| `vsi5130` | 5130 / 5130 | **63.57** | 62.75 |
| `revsi999` | 999 / 999 | **44.93** | 53.24 |
| `vsti450` | 450 / 450 | **51.33** | 51.33 |
| `dsi` | 1000 / 1000 | **41.80** | 42.20 |
| `egoexo4d_2ab` | 205 / 205 | **26.93** | 26.73 |
| `dev_twins` | 1081 / 1081 | **29.54** | 29.92 |

Per-category highlights:
- `vsi5130`: rel_direction easy 85.25 / medium 82.28 / hard 58.45; size 67.92; appearance order 66.67; abs_distance 47.55; route_planning 46.91.
- `revsi999`: rel_direction forward_easy 80.00 and backward_hard 5.00; counting single 55.00 and multiple 11.84; size 67.11.
- `vsti450`: obj-obj left/right 82.00 and up/down 70.00; camera_displacement 27.80.
- `dsi`: Obj-Cam distance 69.44; Obj-Cam orientation 20.45.
- `egoexo4d_2ab`: 2B-2 40.91; 2B-1 6.80.
- `dev_twins` by category: camera_motion forward 7.76 / reversed 11.00; multi_instance_disambig 9.38; relative_size_neighbor_guard 65.12 / swap 90.70.

`dev_twins` ordinary vs twin, computed from `merged_preds.jsonl` with the `is_ordinary_non_twin` flag:
| Subset | n | Micro % | Macro % | parse_none |
|---|---:|---:|---:|---:|
| Ordinary (6 categories) | 501 | 17.15 | 18.17 | 0 |
| Twin (7 categories) | 580 | 40.95 | 39.29 | 178 |

The 178 unparsed twin answers come from `motion_yaw_reversed` (46), `chiral_direction_toward` (40), `motion_yaw_forward` (38), `relative_size_neighbor_guard` (26), `chiral_direction_away` (24) and `relative_size_neighbor_guard_swap` (4). In these items the model writes a number such as `<answer>21</answer>` where the question asks for a label or option, so the parser rejects it. Truncation does not cause them: only 11 generations hit the token cap.

## 4. Throughput (H100, bf16, batch 1)
- Aggregate: 8,865 items in 1,268 s (slowest shard) = **6.99 items/s** across 4 GPUs, or **1.75–1.89 items/s per GPU**.
- Latency: p50 **256.2 ms**, p95 **519.2 ms**, mean 345.9 ms per item.

GCS outputs under `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/b1_m544_eval6_v1/`:
- `merged_receipt.json` (12,486 B)
- `merged_tables.md` (3,065 B)
- `eval7_receipts_b1_m544_eval6_v1.tar` (8,437,760 B, local `sha256 ff194805768cc10da4e86167179af2863bfc40f217c940147e5c497159d2c489`): 4 shard receipts, per-shard and merged preds, shard and merge logs.

Local copies are in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/b1_m544_eval6/`:
- `merged_receipt.json`, `merged_tables.md`, `sacct.txt`, `job_177412.{out,err}`
- the tar above, with shard receipts and `merged_preds.jsonl` extracted under `receipts_tar/out/`

Untouched: preempt jobs `174491`/`174492` (still pending), Stage-2 `177075`. Nothing was written to Orchard `/project` or `/home`, and no code, Git or deletions were run.
