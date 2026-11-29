# Receipt: Carbon P0/P1 remediation + `egoexo4d_2ab` media resolver (2026-11-29, lane `spatial_v2_v11/fix_carbon_p0p1_and_egoexo_resolver`)

No Orchard or Slurm jobs, no git, no deletions, no GPU use. Edits were made on trinity-2-18 `/scratch/jjyeung/orch_home_distill` and synced to `trinity-2-28.ib` (md5 match). Before the sync, the trinity-2-28 copies matched my pre-edit base byte for byte; they are saved at trinity-2-18 `/scratch/jjyeung/fix_carbon_remote_pre/`.

## Fixes
| Finding | File | Change |
|---|---|---|
| egoexo resolver | `spatial_v2/stage3_data.py` | New branch 1b handles `media.frames` (`[cam, idx, t]`, path strings or dicts). It joins `frames_dir/frame_name_fmt` under every media root (also `egoexo4d_2ab[_frames]/`). It fails closed if any listed frame is missing, returns per-frame seconds, and sets `pinned_indices` from `frame_packet.exo_refs`. In the builder, the 32-anchor and view subsampling keep the pinned frames. Without this, 12 `2B-4` causal items (73 Aria frames + 2 exo refs) silently dropped one exo ref. With no pins, behaviour is unchanged for every other benchmark. |
| P1-7 | `work_nav_e2e_vla/nav_policy.py` | `from_backbone(spatial_v2)` uses `cold_load_consolidated_bundle(..., dtype=)`. New `resolve_spatial_v2_tokenizer_dir` checks `<bundle>/tokenizer/` first, then `<bundle>/`. |
| P1-8 | same | Snapshot/restore and enforce now also cover text and vision `rotary_emb`/`rotary_pos_emb` `inv_freq` and `original_inv_freq` buffers, plus frontend geometry, across `.to()`, `.bfloat16()` and new `.half()`. |
| P1-1 | `spatial_v2/train_stage2.py` | Rank 0 writes inside `_write_stage2_payload`. It drops `payload`, `full_sd` and `full_opt_sd`, then runs `gc.collect()` and `_malloc_trim()`. All ranks then meet at `_post_save_barrier()`, a lazily created gloo group with a 2 h timeout (`STAGE2_SAVE_BARRIER_TIMEOUT_S`), so the NCCL watchdog does not fire during a long upload. |
| P0-1 / P1-3 / P1-6 | `orchard_nav_s2_launch.sh` | DA3 src+deps are staged from `stage2_data_v1` (both objects exist in GCS) and checked with `import addict, depth_anything_3.cfg` before the ~50 GB shard download. Args are `STEPS="${1:-${STEPS:-2500}}"` and `SEED="${2:-${SEED:-17}}"`, checked to be integers, and the header is fixed. Also: `PYTHONDONTWRITEBYTECODE=1`. A non-zero rc or a missing `TRAIN_COMPLETE` now fails. After upload, the script runs `gcloud storage ls` on 3 objects and compares bundle file counts. |
| P0-1 / P1-3 | `orchard_train_nav_vla.sh` | DA3 staging and the import preflight run when `ARM=V2` or `SPATIAL_V2_BUNDLE` is set. Args are `ARM`/`STEPS`/`SEED` with an env fallback. |
| P0-3 / P1-6 (+P0-4 eval) | `orchard_vla_libero_s2_launch.sh` | Orchard `cfg/{libero,plus}/config.yaml` is copied into `${WORK_ROOT}/libero_cfg_{master,plus}/`. If the source is missing, a config is generated from the cell root. Each cell runs with `LIBERO_CONFIG_PATH` set to its own copy, never `~/.libero`. `EVAL_PYTHON_BIN` defaults to `${E_LB}/bin/python` when that is executable. Also: `PYTHONDONTWRITEBYTECODE=1`, and the eval upload plus `ls` check now fail closed (was `|| true`). |
| P1-4 | `spatial_v2/orchard_submit_gcs.sh` | After the SHA-verified extract, the script exports `CODE_ROOT=${W}/code`, or the parent of a nested `spatial_v2/`. |
| P1-5 | `orchard_stage3_launch.sh`, `orchard_eval_qa_launch.sh` | The fail-closed guards moved below the `EXIT` trap install. |

## Tests (CPU, `CUDA_VISIBLE_DEVICES=""`, trinity-2-28, logs in `/scratch/jjyeung/fix_carbon_pytest_20261129/`)
- New tests:
  - `test_egoexo4d_2ab_frame_list_resolves_under_media_root`
  - `..._causal_exo_refs_survive_anchor_and_view_subsampling`
  - `..._all_staged_items_match_frames_tar_listing` (all 205 items against the tar listing)
  - `test_qwen35_nav_policy_casts_keep_rotary_inv_freq_and_gdn_fp32` ×4
  - `test_spatial_v2_backbone_uses_cold_loader_and_tokenizer_subdir`
  - `test_s2_save_checkpoint_post_save_barrier_and_heap_release` (2-rank gloo)
- Full 7-file run under p1cpu (5.12.1) and tf530 (5.3.0): 148 passed and 4 failed in each env. All 4 were my new cast test, which required `conv1d` FP32. That is an FSDP2 grouping invariant that no cast path protects, including `stage2_model`. I changed the test to check the 72 GDN params and rotary buffers.
- Rerun of `test_stage3_core`, `test_stage3_eval` and `test_nav_qwen35_fsdp2`: **89/89 pass in both envs**, 0 skips.
- `bash -n`: all 7 launchers OK.
- Real-media check on trinity-2-18, against the tar extracted to `/scratch/jjyeung/fix_carbon_egoexo_media`: `preflight_media` gives 205/205 `frames`, all 205 build inputs, and in all 12 exo-ref items the refs survive into the views.

## GCS code tars (pre-upload sidecars matched the local copies; member lists kept; only this lane's files refreshed; no other member differs from the working tree; re-downloaded and passed `sha256sum -c`; byte counts match)
| object | bytes | sha256 |
|---|---|---|
| spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst | 342,211 | f22c174eeef273070134e4a19a2e1eb451942ee4035eb773a24f0b0f8442d7b6 |
| spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst | 403,520 | 7de283b879f11e752ddd210ddb9fe90b620d00f623e924c1c11213ccfb0db744 |
| nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst | 94,710 | 82af2f5211643538126e87bb1dd741fee942a4b40544d809c4a73c7c2be93529 |
| vla_libero/code/vla_libero_s2_code_v1.tar.zst | 53,090 | 78d38c0708869721645f59e19f88c8dabf8480a7633ee2e8654e7770a6115d3f |

The previous tars are kept as `bluesky_20261128/logs/*.tar.zst{,.sha256}.prev_m3`. The repack script and its report are in `/scratch/jjyeung/fix_carbon_repack/`.

## Open risks
- I have not checked that `e_lb` can run `eval_spatial_v2_libero.py`, which needs torch, transformers and `spatial_v2` imports. If it cannot, set `EVAL_PYTHON_BIN=${E_SV}/bin/python`.
- The contents of Orchard `cfg/{libero,plus}/config.yaml` are copied without being read here. Each cell's `--expected-libero-root` guard checks only which `libero` package was imported, not the YAML paths.
- For `egoexo4d_2ab` multiview items (5 cams × 6 times = 30 frames), the default `num_views=16` keeps about 3 of the 6 times per camera, so a question time (first or last) can drop out for some cameras. I recommend `num_views=32` for this benchmark; I did not change it.
- `eval_qa` still needs `egoexo4d_2ab.jsonl` and the frames tar under the GCS manifests and media prefixes. This lane did not upload either.
- Not tested on GPU: the gloo save barrier under real NCCL FSDP2 with `SAVE_EVERY>0`, and DA3 staging on Orchard.
- Not addressed (outside this brief): P1-2, the coverage gap in the forkserver pickling test.
