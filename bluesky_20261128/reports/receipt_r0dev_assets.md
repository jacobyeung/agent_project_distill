# Receipt: L2 `spatial_v2_v11/r0dev_assets` (R0-dev evaluation assets)

Status: 2026-12-01 ~04:40 ET. The assets are built, uploaded and proven to load on Orchard (CPU job 178372). The L3 scripts are dry-run verified and have not been submitted. Working directory: `stage/r0dev_eval/`.

## Source and frames
- **Questions.** `stage/debug_s3_qa_gap/r0dev/out/qsets/R0_QUESTIONS_dev_f32.jsonl`, sha256 `b4e278f2…a181`; the copy on trinity-1-18 has the same hash. It holds 2,169 rows on 98 rooms. `R0_DEV_ROOMS.txt` lists 100 rooms; two have no items (`7dab70c8c8`, `c29b5e479c`).
- **Frames.** The 3,136 needed frames (98 rooms × 32) came from the local copy on trinity-1-18 (`/scratch/jjyeung/orch_n30/b10_reserve/frames/scannetpp/`). They went to trinity-2-28 `/scratch/jjyeung/r0dev_l2/` by a tar pipe over `.ib`. **No NFS bytes were read.** The 3.8 GB `/data3` archive was only `ls -l`'d.
- **Frame check.** All 3,136 frames match the per-frame sha256 in their room's frame manifest. All 98 room manifests match `FRAMES_MANIFEST.json` (`manifest_sha256`, `r0_split=R0-dev`) (`stage/r0dev_eval/verify_frames_remote.out`).

## Manifest `r0_dev.jsonl` (sha256 `11b531c8bdcc579b830a9cb2caef4d4a7fa92f2c54a5b6c3ef2754f4fa7fa843`, 5,104,085 B)
- **Converter.** `convert_r0dev.py`.
- **Row fields.** qid `r0_dev:<qid>`, category = `question_type`, `answer_type` (mcq when options exist, else numeric), `gold` = the source answer string, `options`, `question`, `scene_id` = `scannetpp/<room>`. Media holds `dataset`, `fps`, 32 `frame_paths` under `r0_dev_frames/scannetpp/<room>/<frame:06d>.png`, and per-anchor `timestamps` in seconds.
- **Dropped generator fields.** `gt`, `subtype`, `unit`, `gen_version`, `num_frames`.
- **Item counts.** 1,103 mcq and 1,066 numeric items, in nine categories.
- **Duplicate qids.** The source repeats two qids, each appearing twice with different option orders: `r0_5f3b5ae38f23ff697994` and `r0_c07cd9b246d953847b90` (appearance order). The converter suffixes them `.1` and `.2` in file order.
- **No gold in input** (`check_manifest.py`, output in `out/check_manifest.out`):
  - The sealed `load_items` path raises on gold keys, tool text and duplicate qids; all 2,169 items load.
  - 0 gold-key paths appear in `model_input`.
  - 0 `model_input` values equal the item's gold.
  - 0 numeric golds appear as a token in the question.
  - Every gold is scorable: `gold_letter` resolves for every mcq item and `parse_number` for every numeric item.
- **Item set.** `item_set_sha256` = `c281b3d6…57ae`.

## Media `r0_dev_frames.tar`
- sha256 `4580631944494986175f8d69856cdb755b9e04d8b12bdf7eaef59aa30a407c5f`, 797,685,760 B, 3,136 PNG members.
- Built deterministically: sorted names, owner 0, fixed mtime.
- Its members equal the manifest's frame paths exactly: 0 missing, 0 extra.

## Code tar `spatial_v2_code_s3_v11_r0dev.tar.zst`
- sha256 `b78cf62f142238b75feb46104802fc95ff7b0695e6da76b7f13cbd65bdd96d23`.
- Rebuilt member by member from `159e269e` (`build_code_tar.py`, PAX/ustar like the original). Only the two edited files differ.
- **Diff** (`stage/r0dev_eval/r0dev_vs_159e269e.diff`, sha256 `6f83cb22…b803`):
  - `eval_7bench_qa.py`: +2 lines, the `r0_dev` registry entry (expected 2,169, no lineage, macro over categories).
  - `orchard_eval_qa_launch.sh`: `GCS_R0DEV_URI` default; `r0_dev` in the benchmark allow-list; the r0_dev manifest staged from that prefix; the media tar staged and extracted when `r0_dev` is requested.
- **Member comparison** (`out/tar_compare.json`): 54/54 members, same order. Only those two files differ, in content, size and mtime.

## GCS (new objects, uploaded with `--no-clobber`)
- `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11_r0dev.tar.zst` (+ `.sha256`)
- `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_r0dev_v1/manifests/r0_dev.jsonl` (+ `.sha256`)
- `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_r0dev_v1/media/r0_dev_frames.tar` (+ `.sha256`)

The new `stage3_eval_r0dev_v1/{manifests,media}` prefix mirrors `stage3_eval_v1/{manifests,media}`.

## Load proof (Orchard `preempt`, CPU only, no model)
- **Job 178372** (`setup_check_job.sh`, log `gs://…/spatial_v2/eval_r0dev_20261201/setup_check/job_178372.log`), COMPLETED 0:0 in 42 s. It:
  - fetched and sha-checked the code tar as the submit helper does;
  - ran the fetched launcher's own allow-list and step-1d staging lines (manifest and media `sha256sum -c` OK);
  - ran `collect_items`: 2,169 items;
  - ran `preflight_media`: 2,169 resolved as `r0_dev:frames`;
  - selected views for all items: 16 of 32 anchors each;
  - built full HF inputs (Qwen3.5-9B processor, B0 protocol, with and without prefill) for 27 items.
- Decisive line: `R0DEV_SETUP_OK n_items=2169 preflight_ok=2169 hf_inputs_built=54 item_set_sha256=c281b3d6…`.
- **Job 178373** (`setup_check_job2.sh`, log `…/setup_check/job_178373.log`), COMPLETED 0:0 in 10 min 43 s. It ran the sealed-bundle builder `build_zero_tool_eval_inputs` over **all 2,169 items** with the v1.1 bundle tokenizer: every frame decoded, and every item gave `rgb_qwen` of shape (1, 16, 3, 320, 320). Decisive line: `R0DEV_SETUP_OK n_items=2169 bundle_builder=build_zero_tool_eval_inputs tokenizer=s3_v11_final elapsed_s=619`. This closes the gap Codex named: the explicit-path preflight alone does not check that files exist.
- **Independent read.** Codex `gpt-6.2-astra` (high, read-only) returned `VERDICT: OK` (`stage/r0dev_eval/codex_read/final.md`). Its notes:
  - The Python CLI default `--benchmarks all` now expects `r0_dev.jsonl` too. The launcher still rejects `all`, but `EVAL_EXTRA_ARGS='--benchmarks all'` could reach it.
  - Write benchmark lists without spaces (`dsi,r0_dev`).
  - Set `GCS_CODE_TAR` explicitly, because the helper defaults to the sealed tar.

## Room overlap (design claim verified)
- **Exclusion lists** (trinity-2-28 `/scratch/jjyeung/orch_n30/nvkey1/work/excl`):
  - The directory digest equals the code's `CANONICAL_K1_EXCL_DIR_SHA256` `0285de23…`.
  - All 98 R0-dev rooms are in its `R0_ROOMS.txt` (372 rooms), the list `Stage2RoomExclusionGuard` loads (`data_k1_local.py` 96–106, `stage2_data.py` 138–147).
  - None of the 98 is in dev-S1, BENCH_v2, withheld-80 or K1_SPLIT.
- **Training streams.** None of the 98 room ids appears in the K1 manifest `a40fbc19.json` or in E05 v2 (`30e40631…`, 5,476 rows).
- **Benchmarks.** None appears in the six benchmark manifests (vsi5130, revsi999, vsti450, dsi, egoexo4d_2ab, dev_twins).
- **Not checked.** Whether the K1 tar's own `exclusions/` on Orchard equals this directory; the guard's digest check covers that at run time. E05 v3n, which does not exist yet; L1 must keep R0 rooms out.
