# Receipt: LIBERO B0/B1 audit and remaining 3 eval manifests (2026-11-29)

## 1. LIBERO B0 (job 176727) vs B1 (job 176717): −14.04 pp is the correct pooled delta; −13.2 pp is not reproducible
Source: per-episode `w*.jsonl` from `/project/community/jjyeung/45e92888780e/runs/{B0,B1}_spd5_s0_s17_k10/eval/{step_10000/libero_spatial,step_10000_plus/plus_camera_libero_spatial}/` (read-only, 1 tar stream, 727 KB; copy at `bluesky_20261128/zp_work/libero_eps/`). Paired by (task_id, trial); key sets identical.

| Slice | B0 | B1 | both ok | B0 only | B1 only | neither | McNemar exact p |
|---|---|---|---|---|---|---|---|
| libero_spatial (n=500) | 436 (87.20%) | 425 (85.00%) | 389 | 47 | 36 | 28 | 0.272 |
| plus_camera (n=376) | 313 (83.24%) | 201 (53.46%) | 179 | 134 | 22 | 41 | 8.7e-21 |
| pooled (n=876) | 749 (85.50%) | 626 (71.46%) | 568 | 181 | 58 | 69 | 6.6e-16 |

- Pooled delta = (626−749)/876 = **−14.04 pp**. Suite-macro delta = −15.99 pp. Per-task-macro delta = −29.07 pp.
- No weighting of the logged episodes gives −13.2 pp; the "85.0 / 71.8 / −13.2" figures have no matching source. No `compare_arms` output exists on Orchard (the `runs/` dirs hold only `summary.txt`/`w*.jsonl`). Cite −14.04 pp, p=6.6e-16, discordant 181 vs 58.
- Zero Orchard writes. The SSH helper `.orch_ssh.sh` does not exist; I used `.../orch_n30/tools/ossh.sh` (shared `orchard` host alias).

## 2. resti_clean: lineage exclusion built and uploaded; question file BLOCKED
- Uploaded `resti_lineage_exclusions.json` (sha256 `db108e0db53707ccccb10b85ff90600ba368fa4fbf776c0aefe99d8338e6068c`) + `.sha256` to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/manifests/`. Format: `{"resti_clean": {"qids": [], "scene_ids": []}, "_meta": {...}}`. `load_lineage_exclusions` parses it.
- Evidence for the empty list: 150 ReSTI ScanNet scenes (checked by scene and by room) vs all 300 K1 captures (162 ARKitScenes, 87 ScanNet++, 51 ScanNet): 0 overlaps by scene or room. 0 overlaps with `dev_scene_exclusions`, `WITHHELD_ROOMS_80`. All ReSTI ScanNet scenes are in `benchmark_scene_exclusions` v2 `ReSTI_scannet_scenes`, which Stage-2/3 manifests were built against. Waymo (100 videos) and Omni6DPose (119) appear in no training manifest (listed as excluded `other_corpora`). Not checked: Stage-3 dyn4d sources and hab_multifov (synthetic) at scene level.
- **Blocker:** `KEY_resti1782.json` has only gold letter, task, video, times, no question text or options. `sti_bench/qa.parquet` reproduces the answer only for 606/1782 (gold detail match); 314 `resti-grounding-v2`, 185 `resti-orientation-v1` and the `rem6` rows were regenerated. The question file lives at `trinity-0-13:/scratch/jjyeung/newbench/questions/` (forbidden host). `raw_built/resti_raw.json` has only 110 parquet-consistent rows (107 exact, 3 mismatched), so I did not publish it as `resti_clean.jsonl`. **Need:** the regenerated ReSTI question file, copied by an agent allowed on 0-13 (or a ruling to use the 110/606 parquet-consistent subset). Because the exclusion set is empty, `resti_clean.jsonl` needs no row filtering.

## 3. hd_epic: BLOCKED on gold
- Copied `hdepic_fl_152.jsonl` (43,447 B, sha256 `9066a962…`) and `KEYS_p9_fl.jsonl` (72,757 B, sha256 `d5469146…`) to `stage3_eval_assets/raw_hdepic/`; also `q_fl_setB.jsonl` (271,420 B, no gold).
- **The join gives 0/152.** `KEYS_p9_fl.jsonl` keys the *other* 348 of 500 fixture-location questions: the 152 `hdflN` ids and the 348 `3d_perception_fixture_location_N` ids are disjoint and together cover exactly 0..499. Gold for the 152 sits in the scorer input `/scratch/jjyeung/lv_pt_1122/scorer/hxrep/P7/scorer_inputs/3d_perception_fixture_location.json`. That path is absent on 2-28 and 2-23; the check on trinity-3-30 hung (SSH timeout), so I stopped without retry. The keepset tars (r3714/r3715) hold no key files.
- Media: 12 recordings, planner-resolution videos `/scratch/jjyeung/lv_build_1122/hd/videos_planner/<sid>.mp4` (host not found; not on 2-28), **7,186,571,431 B (6.69 GiB)** from the upload records in `lv_me_1122/data/src/hd_UPLOADS.json`.

## 4. egoexo4d_2ab: BUILT, VERIFIED, UPLOADED
- `egoexo4d_2ab.jsonl`: 205 rows, 64 takes, 943,740 B, sha256 `5898cb31cd5d90a17255cb223a48a3e14976ec64d0555770355e1052031f0a32`, uploaded with `.sha256`. Source hashes match `BANK_HASHES.json` (QUESTIONS_PUBLIC_V2 `a01ab54e…`, KEYS_PRIVATE `9194c88b…`, MANIFEST_PERMITTED_INPUTS `69e10582…`). The files are in volatile `/dev/shm/jjyeung_t2_heldout_work` on trinity-1-3.
- 205/205 gold join and letter/label assertions pass; `load_items` loads all 205; gold self-scores 205/205. Categories: 2A-1 40, 2A-3 28, 2A-4 40, 2B-1 25, 2B-2 22, 2B-3 25, 2B-4 25.
- Answer types: 127 `mcq`; 53 `mra`→`numeric` (MRA scoring); 25 `mcq+mra` (2B-3) → `mcq` letter only. The evaluator cannot score the half-credit metres part, so 2B-3 scores differ from the T2 official scorer.
- **`BENCHMARKS["egoexo4d_2ab"]["expected_count"]` is 210; the file has 205, so `run` raises unless `--allow-count-mismatch` is passed or the registry is changed to 205** (I did not edit `spatial_v2/`).
- Media on trinity-1-3 (`/dev/shm/jjyeung_t2_heldout_work/frames/`): 6,119 JPEGs + 64 `calib.json` = 246,800,578 B (235 MiB) for the 205 questions' permitted frames (rel. path `frames/<take_name>/<camera>/f<idx:06d>.jpg`; per-item list in `media.frames`). Raw videos ≈ 26 GB (1,215 files, per the earlier gap report; not re-measured). Staging 235 MiB of frames as a tar is the cheap next step. `/dev/shm` is volatile.

## 5. Other
- Written only under `stage3_eval_assets/` (builder `build_scripts/build_ego_and_resti_lineage.py`; raw copies `raw_hdepic/`, `raw_egoexo4d/`, `raw_resti_lineage/`) and this receipt. `MANIFEST_PERMITTED_INPUTS.jsonl` is 7.05 MB (above the 5 MB guidance; JSONL only).
- GCS manifests prefix now holds 16 objects including `egoexo4d_2ab.jsonl(+.sha256)` and `resti_lineage_exclusions.json(+.sha256)`.
