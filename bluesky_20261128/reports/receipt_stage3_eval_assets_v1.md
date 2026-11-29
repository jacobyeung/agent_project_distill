# Receipt: Stage-3 eval assets v1 (lane `spatial_v2_v11/prep_stage3_eval_assets`, 2026-11-29)

## Uploaded to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/` (14 objects, 103.7 MB; throttled to 7 MB/s)

`manifests/` (each with `.sha256`; local copies in `trinity-2-18:/scratch/jjyeung/stage3_eval_assets/up/`):

| File | Items | sha256 (first 12) | Check |
|---|---:|---|---|
| `dev_twins.jsonl` | 1,081 | 5d3fca337ddb | `load_items` ok, 0 missing gold |
| `vsi5130.jsonl` | 5,130 | 83302918eadb | ok |
| `revsi999.jsonl` | 999 | 73e96341423b | ok |
| `vsti450.jsonl` | 450 | 83e64352af0c | ok |
| `dsi.jsonl` (new) | 1,000 (4 augs, all MCQ A-D) | ccc9e0f2d9922 | ok; scorer returns 1.0 for the gold letter |
| `resti1782_answer_key_raw.json` (new, raw key only) | 1,782 | 502361b23209 | not a normalized eval file (see gaps) |

`geom/habitat_rand100_smoke20_rgb_gtdepth_100frames.npz`: 99.1 MB (Hab90 input), sha `5a2fa66a166b…`.

## DSI source
- Questions: `/home/jjyeung/agent_project/agent/rounds/candidates/r1803_gemini_split_dsi1000_point4d32_coordfix_noverifier_motiontools_rev1/runtime_questions_1000.json`. Options sit inside the question text.
- Gold: `trinity-2-23:/scratch/jjyeung/req309_1118/keys/DSI_GT_KEY.json` (1,000 qids; qid sets are identical).
- Build: `raw_built/dsi_raw.json` → `eval_7bench_qa.py prepare --benchmark dsi`.

## Remaining gaps
- **`resti_clean`:** key found at `trinity-2-23:/scratch/jjyeung/req309_1118/keys/KEY_resti1782.json`. It holds gold letters, task, video and times for 1,782 ids, but no question text or options. The options differ from `sti_bench/qa.parquet` (same video and task, different answer letters), so a join is impossible. The regenerated question file is probably `trinity-0-13:/scratch/jjyeung/newbench/questions/` (SSH timed out; no retry). Still missing: the lineage exclusion manifest. `benchmark_scene_exclusions.json` in `trinity-2-28:.../orch_n30/nvkey1/work/excl/` is a candidate only (a training-lineage question, not confirmed).
- **`R0-dev` (100 QA) and `B0` baseline preds:** `trinity-0-13` only (`eval_Cp1_m200_r0dev_013/`); unreachable.
- **`egoexo4d_2ab` (210):** `trinity-0-13:/scratch/jjyeung/ego_tracks/track2_full210/questions/`; unreachable. Answer key still unknown.
- **`hd_epic`:** questions at `trinity-2-28:/scratch/jjyeung/lv_pt_1122_t714/questions/hdepic_fl_152.jsonl` (no gold field; 152 qids, 131-qid subset in `FL152_rem131.txt`). No answer key found on 2-28; the 128-vs-152 ruling is still open.
- **`dev_twins` media:** the cache has only teacher features (`vis_tokens_4x4.npy` 251 MB, `scene_se3_slots.pt` 110 MB, `prompt_l8_tokens.npy` 1.6 GB, none of them model inputs). Item frames come from ScanNet and ScanNet++ scenes (28 rooms; contact frames in `media`). Not uploaded because the K1 frames dir is 4.9 GB with no per-room split.

## Media size estimates (NOT uploaded; `ls -l` directory totals only, no `du`)
- STI videos: ScanNet 504 MB (150 files), Waymo 238 MB (100), Omni6DPose 246 MB (121); ~1.0 GB in total. ReSTI uses a 1,782-question subset of them.
- ReVSI `32_frame/`: 451 MB (381 entries).
- DSI frames: ~12 MB per clip (32 PNGs of ~370 KB), 8 frame dirs listed in the lane; full 1,000-question coverage is unmeasured.
- `vsibench_videos/` (`arkitscenes`, `scannet`, `scannetpp`), Ego-Exo4D and HD-EPIC keepsets: not measured; `du` is forbidden on NFS. The `r3714/r3715_hdepic_keepset_20261128.tar.zst` tars are not on `trinity-2-18` or `2-28` `/scratch`, so look for them elsewhere.
- None of this media is on GCS (only `dyn4d_*`, `s2_v11_smoke20`, `stage2_data_v1`, `stage3_eval_v1`).
