# Receipt: Carbon audit #2 remediation (2 P0 + 5 P1), 2026-11-29

Lane `spatial_v2_v11/fix_carbon_audit2_b0_ego_vla`. This lane submitted no Orchard or Slurm jobs, ran no Git, deleted nothing, and used no GPU. Edits were made on trinity-2-18 and synced to `trinity-2-28.ib`; md5 matches on both nodes. Before the sync, the 2-28 copies matched the pre-edit base, which is saved at 2-18 `/scratch/jjyeung/fix_carbon_audit2_20261129/orig/`.

## Fixes
| Finding | File | Change |
|---|---|---|
| P0-1 prompt | `spatial_v2/eval_7bench_qa.py` | `HF_FORMAT_INSTRUCTION` is appended to the B0 user turn. It is on by default; `--no-hf-format-instruction` turns it off, and so does `HF_FORMAT_INSTRUCTION=0` in the launcher. `hf_generation` now records `hf_format_instruction`, the instruction text, and `image_processor_kwargs`, and merge requires these to be identical across shards. |
| P0-1 cap | `eval_7bench_qa.py`, `orchard_eval_qa_launch.sh` | `--max-new-tokens` defaults to 128 in HF mode and 32 for bundles. The launcher applies the same defaults by mode, and both can be overridden. |
| P0-1 parser | `eval_7bench_qa.py` | `parse_label` now accepts `answer\s*(?:is)?\s*[:\-]?`, so "The answer is whiteboard" parses to `whiteboard`. |
| P0-1 health | `eval_7bench_qa.py` | Each row now carries `n_new_tokens` and `truncated`. Shard and merged receipts carry `parse_none_count`, `truncated_count`, and an `output_health` block (per benchmark, plus `truncation_unknown_count`). `merged_tables.md` prints one line with both counts. |
| P0-2 grounding | `spatial_v2/stage3_data.py` | Camera-labelled frame lists (`media.frames`, i.e. egoexo4d_2ab) now get the header `Views (1-indexed): [1: aria03@00:58.2, ...]`. The times are capture times, even under `reverse`. When more than one camera is present, every camera's first and last frame (by time) is kept, together with the `exo_refs` pins, through both the 32-anchor and the `num_views` subsampling. `view_cameras` is added to the views and to `eval_media_meta`. Every other benchmark still uses `format_frame_index_prompt`, byte for byte. |
| P0-2 parser | `eval_7bench_qa.py` | `parse_mcq_letter` accepts `;`, so `A; 1.5` parses to A. `A; B` still returns None. |
| P1-5a | `eval_7bench_qa.py` | `_is_toolchain_basename` now also accepts triplet and versioned compiler names (`x86_64-conda-linux-gnu-cc`, `gcc-11`, `clang-17`, ...). A `/triton/` stack frame is still required. |
| P1-5b | `eval_7bench_qa.py` | `hf_image_processor_kwargs` applies when H*W is below the processor's `shortest_edge` floor. It passes `size={"shortest_edge": rounded H*W, ...}` through `HFBaselineAdapter` and `ImageOnlyVLProcessor`, so a 128 px view gives `grid [1,8,8]` instead of `[1,16,16]`. At 320 nothing changes. |
| P1-1 | `work_vla_libero_s2/eval_spatial_v2_libero.py` | `merge_eval_summary` keeps earlier cells in the same `--out-dir` and replaces only the cells it re-ran. It recomputes `paired_cam_drop_pp` over all cells, pairing cells of the same suite, and adds `paired_cam_drop_pp_by_suite` and `latency_by_cell`. A summary from a different bundle fails closed. |
| P1-2 | `train_spatial_v2_libero.py` | When no row is VLA-valid, `0.5*l_pair_extra` is multiplied by 0.0 and the metrics return only `{total_loss, vla_valid_rows: 0}`, so step means skip that microbatch. |
| P1-3 | `orchard_vla_libero_s2_launch.sh` | When `GCS_LIBERO_TAR` is set and `SUBSET_JSON` is not, the launcher looks for `${LIBERO_DATA_DIR}/subsets/${SUBSET}.json`, then `${ORCHARD_LIBERO_ROOT}/kit/subsets/${SUBSET}.json`, or uses `SUBSET` itself if it is a `.json` path. If none exists it stops with a fatal error, so the subset and AV1 preflights always run. |
| P1-4 | `train_spatial_v2_libero.py` | Stage 4 now resets `optimizer_steps=0` and `trained_subsystems`. `run_summary` and the bundle metadata record `parent_optimizer_steps`, `parent_trained_subsystems`, and `cumulative_optimizer_steps`. |

## Tests (CPU, `CUDA_VISIBLE_DEVICES=""`, trinity-2-28; logs in `/scratch/jjyeung/fix_carbon_audit2_pytest_20261129/`)
- New tests in `test_stage3_eval.py` (6): label and semicolon parsers; format instruction on/off and token caps; parse_none and truncated counts in receipts; egoexo camera@time header, per-camera first/last frames, single-camera header unchanged; triplet `$CC` allowed only from a Triton frame; small views not upscaled (real Qwen3.5 processor).
- New tests in `test_vla_libero_s2.py` (3): multi-cell summary merge and `paired_cam_drop_pp`; zero gradient from the pair term on an all-invalid batch (a valid-batch sanity check shows the term does move gradients); Stage-4 steps = 2, parent = 10, cumulative = 12.
- Full run of `test_stage3_eval.py`, `test_stage3_core.py` and `test_vla_libero_s2.py`: **110 passed, 0 skipped** under p1cpu (5.12.1) and under tf530 (5.3.0). `bash -n` passes on both launchers.

## md5 (identical on 2-18 and 2-28)
eval_7bench_qa.py 24a064ca70ad526f5e785d6fe3fc2037 · stage3_data.py 3ae35a90469e4504ec4c3bfca5f06f05 · orchard_eval_qa_launch.sh 0aefb8ad767685a7ae04caadc0dce5f5 · test_stage3_eval.py bfeedbc6e3e4aa459640ec706cd28b22 · eval_spatial_v2_libero.py adbbaa39c49885378d26cab0650b4db1 · train_spatial_v2_libero.py 7ab583fe2d3622eee07938b5ca082c6a · orchard_vla_libero_s2_launch.sh 98586598b8dbee4ca325f81eaff1415f · test_vla_libero_s2.py aa2279f5fc63d72b93521b2ee65fe9dd

## GCS code tars
Each tar was repacked from the current GCS object. The member list and order are kept, and only this lane's files were refreshed. No other member differs from the working tree. Each upload was re-downloaded and passed `sha256sum -c` and `zstd -dc | tar -tf -` with exit code 0, and the downloaded bytes match the local build.

| object | bytes | sha256 | previous (kept as `*.prev_m9` in GCS and in `.../tars/cur/`) |
|---|---|---|---|
| spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst (54 members) | 419,735 | 7ce652a9f1d006f07e008f6009d50b147036d741c351298168f6cb66af655f32 | 670e8c4e…, 415,085 B |
| vla_libero/code/vla_libero_s2_code_v1.tar.zst (6 members) | 61,220 | f51ba44dd1615fa0d51812993b4b8b720c867f92a83891918a27aa1cb39fc4d2 | 3e7d2f4e…, 58,581 B |

The repack script and its report are at `/scratch/jjyeung/fix_carbon_audit2_20261129/{scripts/repack.py,tars/repack_report.json}`.

## Open risks
- B0 scores from before this fix (bare prompt, 32-token cap) are not comparable with new runs. The egoexo4d_2ab prompt header changed for both the bundle and B0.
- Not fixed: the egoexo `timestamps` tensor is still sawtooth across cameras while `frame_indices` are monotonic (audit P0-2.1, last clause). This was outside the brief.
- The `spatial_v2_code_v11` tar (Stage 2) does not include the eval files, so it was not rebuilt.
- In P1-3, the `${LIBERO_DATA_DIR}/subsets` check can only run after the 43 GB tar has been pulled; the Orchard kit path needs no pull.
- Nothing here was tested on GPU or Orchard.
