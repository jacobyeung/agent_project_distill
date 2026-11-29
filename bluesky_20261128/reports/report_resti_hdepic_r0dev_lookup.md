# Lookup: ReSTI questions, HD-EPIC key+videos, R0-dev (off 0-13 / 3-30), 2026-11-29, read-only, run on trinity-2-18
1. GCS gs://cmu-gpucloud-jjyeung/ (69 top-level prefixes, listed via gcloud_orchard.sh): none is named resti/hd/epic/r0/fixture. Depth-1 of spatial_v2, finals_2nd, gcloud, orchard_data_20261103, orchard_next, rp: no matching names. Nothing found there.
2. ReSTI questions: NOT FOUND off 0-13/3-30. /data2/.../external_benchmarks holds only adt, mmsi_video, revsi, sti_bench (no resti). No resti/regen/1782 file in /data3/.../orch_n13_20261026 depth 1 or in distill_design.
3. ReSTI docs only (no question text): long_video/PREREG_102a_resti_packet_fix_route_r4_20261123T2255Z.md, PREREG_102_dynamic_error_audit_resti_20261123T2105Z.md, RESTI_NO_MOTION_TOOLS_RESULT_20261125T1408Z.md.
4. SCORE_INDEX.md does not exist at agentic_information_5.0/SCORE_INDEX.md (path in the lane brief is wrong), so no bank path was read. ReSTI bank not located.
5. HD-EPIC 152 gold key (3d_perception_fixture_location.json): CERTIFIED_HDEPIC_OPEN.md names only trinity-3-30:/scratch/jjyeung/lv_pt_1122/scorer/hxrep/P7/scorer_inputs/. No GCS, /data2 or /data3 copy is named. CERTIFIED_BLUESKY_R1.md also lists only 3-30 paths for the keys.
6. 2-28.ib hd_UPLOADS.json (58,945 B) is a Gemini Files upload manifest (file URIs, expiry 2026-11-24), NOT the gold key.
7. 2-28.ib src/hd/ holds only q_fl_setB.jsonl (271 KB): HD-EPIC question set B text, no answers/gold. Its videos dir /scratch/jjyeung/lv_build_1122/hd/videos_noaudio does not exist on 2-28.
8. HD-EPIC 12 videos (6.69 GiB): no copy found off 0-13/3-30. Gemini Files URIs in hd_UPLOADS.json expired 2026-11-24.
9. Partial HD-EPIC substitutes on /data3 (long_video/): HDEPIC_FL500_ANSWERS/{P9_rows_final_0912Z,P9_rows_flash_final}.json and FALONE_answers.json. These are answers/rows, not the gold key, and I did not open them to check for gold fields.
10. R0-dev: /data2/.../distill_design/R0_RESERVE_20261116/ has R0_DEV_ROOMS.txt (100 ScanNet++ rooms), R0_SCENES.json (320 KB), R0_QUESTIONS_SUMMARY.json (7 KB), FRAMES_MANIFEST.json, DEFERRED.json, R0_REGISTRATION_NOTE.md.
11. R0-dev question JSONL (full 100 questions): NOT FOUND. Only the 7 KB summary exists there. No R0 prefix in GCS.
12. Net: HD-EPIC key, HD-EPIC videos and ReSTI question text appear to live only on 0-13/3-30. R0-dev has a room list and a summary but no full questions off those nodes.
13. Unverified: the 6 HX_TRACES_*.tar.zst under long_video/ARCHIVE_hx and the ARCHIVE_* dirs. I did not open them and did not check for key or video content.
14. Cheapest next step if wanted: open P9_rows_*.json for a gold field. Otherwise wait for 3-30 / 0-13 to recover and rsync the key and videos at --bwlimit=4000.
15. No SSH to 0-13 or 3-30, no deletions, no edits, no Git, no Slurm, and no use of google-cloud-sdk gcloud. SSH went to 2-28.ib only (2 calls).
