# receipt: stage3_media_audit (2026-11-29)
No uploads, no deletes, no git, no 0-13 SSH. Ran from trinity-2-18; read trinity-2-28 via .ib SSH (one batch each).

## 1. GCS prefixes (top-level ls)
- orchard_next/frames/: NEXT S1 S2 S3H S4A VAL bin (orchard training frames; no VSI/VSTI/ReVSI/DSI named)
- orchard_data_20261103/final_v3/: empty/absent at top level
- a15_stage/: s2bxf_0a907652.tar, 02b35e6f/, parts/
- rp/: xw/
- q7..q10, mp3d_e0 not listed (not in task list 1). No benchmark media found by name.

## 2. dev_twins vs K1 bundle
- dev_twins.jsonl: 1081 rows, 30 unique scene_id (not 28): 15 arkitscenes, 6 scannet, 9 scannetpp.
- All 30 are in k1_tree/manifest_train_clean.json captures (field `canonical`), 1920 dense frames, all present in k1_tree/frames (534 MB) => already in k1_stage2_bundle.tar. No dev_twins_frames.tar needed.
- **WARNING: all 30 have k1_split='train'. They are K1 Stage-2 TRAINING rooms, so dev_twins is not unseen for Stage-2.** Not in R0_ROOMS.txt (372 rooms), dev_scene_exclusions.json, nor (checked) the first two exclusion files. WITHHELD_ROOMS_80.json overlap not computed (nested-dict parse error). Orchestrator must decide.
- Bundle frames are content-hash named; map via manifest dense_frames[].path.

## 3. Media sizes (ls -l, single dirs)
- vsibench_videos (512 scene union): arkitscenes 150 files 1,815,453,126 B; scannet 312 files 2,886,718,639 B; scannetpp 50 files 1,032,671,997 B => 5.73 GB total (VSI+VSTI share it).
- DSI frames (8 hashed dirs x 32 files): ~117 MB.
- ReVSI 32_frame (451 MB) and sti_bench (1.0 GB): paths not found in /scratch on 2-28, not located in docs; not packed/uploaded. sti_bench lives at Mind /lab_data (not Trinity).
- Known total: ~5.85 GB + 1.45 GB(reported) ~= 7.3 GB, well under 30 GB; HD-EPIC/EgoExo4D/others unmeasured.

## 4. Canonical refs
- docs/ and evaluation/ (depth 1): no hd_epic (128 vs 152), egoexo4d, resti, or R0-dev hits.
- R0 / dev exclusion copies exist inside k1_tree/exclusions/ (R0_ROOMS.txt 372 rooms, dev_scene_exclusions.json, benchmark_scene_exclusions.json, WITHHELD_ROOMS_80.json, K1_SPLIT.json) on trinity-2-28:/scratch/jjyeung/stage2_gcs_pack/ and in the bundle.
- trinity-2-23 not checked.
