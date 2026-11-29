# Lane: `spatial_v2_v11/fix_audit_stage3` — Remediate All Stage-3 Core & 7-Bench Eval `P0`/`P1` Findings from `audit_stage3_carbon.md`

## Source Audit
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_stage3_carbon.md` IN FULL first (and `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_stage3_bench7_media_upload.md` for exact staged GCS media/manifest URIs).

## Scope (ONLY Stage-3 & eval files in `/scratch/jjyeung/orch_home_distill/spatial_v2/` — DO NOT touch `train_stage2.py`, `orchard_stage2_launch.sh`, `work_nav_e2e_vla/`, or `work_vla_libero_s2/`!)
Allowed to edit:
- `spatial_v2/stage3_data.py`
- `spatial_v2/train_stage3.py`
- `spatial_v2/orchard_stage3_launch.sh`
- `spatial_v2/eval_g3_gate.py`
- `spatial_v2/eval_7bench_qa.py`
- `spatial_v2/orchard_eval_qa_launch.sh`
- `spatial_v2/tests/test_stage3_core.py`
- `spatial_v2/tests/test_stage3_eval.py`
- (and `spatial_v2/stage2_model.py` ONLY if a tiny bug in `audit_stage3_carbon.md` explicitly requires it!)

## Exact Required Fixes (Address EVERY P0 & P1 in `audit_stage3_carbon.md`)
1. **`P0-1` — Eliminate `dev_twins` Train-on-Test QA Leakage in Stage-3 (`stage3_data.py`, `train_stage3.py`, `orchard_stage3_launch.sh`):**
   - Support `--exclude-scenes-file` (and/or `--exclude-e05-qids-file`) in `train_stage3.py` & `stage3_data.py` to exclude the 30 `dev_twins` captures (`835` exact E05 v2 QA rows) from BOTH `Stage3ZeroToolQADataset` AND Stage-3 K1 geometry replay!
   - Wire `orchard_stage3_launch.sh` to pass the `dev_twins` exclusion list by default (derived cleanly from staged `dev_twins.jsonl` or a committed small exclusion file under `spatial_v2/manifests/dev_twins_30_scenes.txt`!) and update `EXPECT_E05_ROWS` accordingly (`4641` when excluded, verified directly against real `trinity-2-28:/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/e05_v2_all_verified.jsonl`!).
   - Document clearly in `eval_g3_gate.py` receipt metadata whether the evaluated checkpoint's parent Stage-2 trained geometry on those 30 K1 rooms.
2. **`P0-2` — Real Media Resolution for All Staged Eval JSONLs (`stage3_data.py`, `eval_7bench_qa.py`, `eval_g3_gate.py`):**
   - Inspect the exact JSONL schemas of all 5 staged files (`trinity-2-18:/scratch/jjyeung/stage3_eval_assets/{vsi5130,revsi999,vsti450,dsi}.jsonl` and `trinity-2-28:/scratch/jjyeung/stage3_eval_assets/dev_twins.jsonl`) AND the exact extracted layouts of our 4 staged GCS media archives (`dsi_frames.tar`, `revsi_32frame.tar`, `sti_bench_videos.tar`, `vsibench_videos.tar` + `k1_stage2_bundle.tar` for `dev_twins`).
   - Update `build_zero_tool_eval_inputs(...)` to resolve `(benchmark, dataset, scene_id, canonical_scene, media)` cleanly to real video files or frame directories under `media_root` (decoding uniform/anchored frames via `cv2`/PIL with antialiased resize matching deployment parity!).
3. **`P0-3` — Counterfactual Transform Fidelity on `dsi.jsonl` & `dev_twins` (`eval_7bench_qa.py`, `eval_g3_gate.py`, `stage3_data.py`):**
   - Preserve `qid` and explicit `eval_transforms` (`reverse`, `hflip`, plus `dev_twins` twin transform metadata!) inside `EvalItem.model_input` (without ever leaking gold answers!).
   - In `build_zero_tool_eval_inputs(...)`: apply exact temporal frame reversal (`frames[::-1]`, reversing frame order cleanly) for `reverse__*` / `reverse_hflip__*` AND exact horizontal image flip (`hflip`, flipping image width axis AND horizontal principal point `cx -> W - cx` if intrinsics provided!) for `hflip__*` / `reverse_hflip__*` (and matching transforms for `dev_twins` twin items!).
4. **`P0-4` — Fix `orchard_eval_qa_launch.sh` Before Step 0:**
   - Stage `da3_src.tar.zst` AND `da3_deps.tar.zst` (`addict`) onto `PYTHONPATH` + upfront Python import preflight (`torch`, `transformers`, `addict`, `depth_anything_3`, `spatial_v2.eval_7bench_qa`, `spatial_v2.stage3_data`).
   - Add nested `CODE_ROOT` detection + point `GCS_CODE_TAR` at `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst`, manifests at `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/manifests/`, and media at `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/media/` (staging `dsi_frames.tar`, `revsi_32frame.tar`, `sti_bench_videos.tar`, `vsibench_videos.tar` cleanly onto `/tmp`!).
   - Raise `MIN_FREE_TMP_GIB=300`, set `#SBATCH --mem=512G`, `MALLOC_ARENA_MAX=2`, `PYTHONUNBUFFERED=1`, default `BENCHMARKS="vsi5130,revsi999,vsti450,dsi"` (all 4 verified ready benchmarks; adding `resti_clean`/`hd_epic`/`egoexo4d_2ab` cleanly as soon as keys/exclusions are passed!).
5. **`P1-1` — Eval Frame Indices, VSTI 32-Frame Anchor Preservation, & Real Video PTS Timestamps (`stage3_data.py`):**
   - Preserve `contact_frames_0idx` on `dev_twins`.
   - On `vsti450` (and prompts referencing `frame K of 32`), ensure 32-frame anchor coverage or explicitly include queried frame indices without exceeding `mrope_max_frames=32` (`frame_indices` always in `0..31`!).
   - Map dense capture directories (`M > 32`) cleanly onto the 32-anchor grid (`0..31`) so `frame_indices <= 31`.
   - Emit real video PTS `timestamps` (in seconds from FPS/frame index) instead of raw integer indices `0..31`.
6. **`P1-2` — Fix `--use-gauge-twins` Crash (`stage3_data.py`):**
   - Only assert `has_lm_target` on `mode == "original"` (and label-preserving `scale` twins); handle `mirror`/`reversal`/`reference_change` gracefully without crashing `Stage3ZeroToolQADataset.__getitem__`, and add a `use_gauge_twins=True` unit test in `test_stage3_core.py`!
7. **`P1-3` & `P1-4` — Harden `orchard_stage3_launch.sh` & `eval_g3_gate.py`:**
   - `orchard_stage3_launch.sh`: default `GCS_BUCKET_PREFIX="${GCS_BUCKET_PREFIX:-${GCS_OUT_URI:-gs://cmu-gpucloud-jjyeung/spatial_v2/${RUN_ID}}}"` (preventing smoke runs from clobbering `s3_v11_final`!), require non-empty `EXPECTED_S2_BUNDLE_SHA256` unless `ALLOW_UNPINNED_PARENT=1`, raise `#SBATCH --mem=512G`, export `MALLOC_ARENA_MAX=2 PYTHONUNBUFFERED=1`, set `SEQ_LEN=192`, add `faulthandler` + per-rank RSS logging + `forkserver` + `del data_iter` at epoch rollover in `train_stage3.py` (matching our `fix_s2_hostram` protection!).
   - `eval_g3_gate.py` & `eval_7bench_qa.py`: forward explicit Orchard `--k1-*`/`--hab-*` flags in `gate_geometry`, and fail closed in `load_adapter` if `tok is None` for non-mock real bundles!
   - Also address any additional P1/P2 listed in the full `audit_stage3_carbon.md`.
8. **Verification (`trinity-2-28.ib`, `CUDA_VISIBLE_DEVICES=""`):**
   - Add real-schema integration tests in `test_stage3_eval.py` & `test_stage3_core.py` testing:
     (a) `build_zero_tool_eval_inputs` on real JSONL item schemas (`vsi5130`, `revsi999`, `vsti450`, `dsi` `std`/`reverse`/`hflip`/`reverse_hflip`, `dev_twins`) verifying `reverse` reverses frame order and `hflip` flips image horizontally (strictly non-identical tensors on counterfactuals!);
     (b) `dev_twins` 30-scene exclusion in `Stage3ZeroToolQADataset` (0 overlap with `dev_twins` rows!);
     (c) `use_gauge_twins=True` in `Stage3ZeroToolQADataset`;
     (d) `frame_indices <= 31` on dense `M > 32` dirs and real PTS timestamps;
     (e) `bash -n` on `orchard_stage3_launch.sh` and `orchard_eval_qa_launch.sh`.
   - Sync ONLY edited/created files in `spatial_v2/` to `trinity-2-28.ib` via `.ib` tar pipe and run FULL `spatial_v2/tests/` CPU pytest (`CUDA_VISIBLE_DEVICES=""`) under BOTH `p1cpu` AND `/scratch/jjyeung/pydeps/tf530` (`transformers 5.3.0`) until **100% PASS**.
   - Report back in <= 15 lines with exact files modified, pytest pass counts, and every P0/P1 closed.

## Hard Constraints
- NEVER edit `train_stage2.py`, `orchard_stage2_launch.sh`, `work_nav_e2e_vla/`, or `work_vla_libero_s2/`.
- NEVER submit any Orchard job or upload to GCS yet.
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER touch GPUs on `trinity-2-28`.
