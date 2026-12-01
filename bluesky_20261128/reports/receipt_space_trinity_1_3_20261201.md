# Receipt: storage cleanup of trinity-1-3 (lane space_owner_1_3_1201), order of 2026-12-01 06:15 PT

Records: /data3/jjyeung/orch_n13_20261026/orch_home_44_1123/SPACE_1124/ (INVENTORY_trinity-1-3_20261201.md, LIVEMAP_trinity-1-3_20261201.md, EVID_trinity-1-3_20261201/, GO_trinity-1-3_batch{5,6}_sp8_*.txt, VERIFY_GO_*_sp8.md, VERIFY2_GO_*_sp8_neon.md). Removal log: SPACE_1124/REMOVED_trinity-1-3.log.

## 2026-12-01 06:16 PT (14:16Z) start
- Free: /scratch 236 GB (85% used); /dev/shm 326 GB free (179 GB used). Ours: /scratch/jjyeung 581 GiB, /dev/shm/jjyeung* 181 GiB.

## 2026-12-01 07:25 PT (15:25Z) batches 5+6 removed
- Free: /scratch 236 -> 308 GB; /dev/shm used 179 -> 66 GB (free 326 -> 439 GB). All 21 lines rc=0; log SPACE_1124/REMOVED_trinity-1-3.log (15:25:08Z-15:25:45Z).
- Removed (RAM): gf_weights Qwen3.6-27B + gemma-4-31B-it-FP8 HF caches (~87 GB), t2_heldout_data egoexo4d pull (24 GB), SAM3 masks lvap_r3509 + 7 lvhd6_r3438_* , lv_cv_arms frames, gf_svc_960{1,3}/cache.
- Removed (disk): req310_1119 (35 GB), relief_n113_1125/om_r3495 (24.5 GB), lv_rb2_1124/runs/{r3540_pv5,r3541} (8.5 GB), r3271_blockC/stage (4.1 GB), pb2_1124/arch_stage/n113_part.tar.zst (1 GB).
- Lists run: GO_trinity-1-3_batch5_sp8_b1stage_pass.txt, GO_trinity-1-3_batch6_sp8_b2seg_pass.txt (GO-only subsets). Check: VERIFY2_GO_b1b2_sp8_codex.md (Codex gpt-6.2-astra; 21 GO, 11 HOLD). Gemini Neon and Carbon readers timed out (API 503s / slow) without a verdict.
- Held by the check: lv_ap_1123/host_r3509 (holds prep/R2_LOCAL_READY.json), pb_flash_scb/shm/{kits,sam3_r3513,media/*,norm_frames} (no go2 release for 1-3 found), rb11_r3598 + lvhd6_r3438_n33{a,b}_h (mask census incomplete).

## 2026-12-01 07:29 PT (15:29Z) batch 7 (previously held lines, settled) removed
- Free: /scratch 308 -> 325 GB; /dev/shm used 66 -> 54 GB (free 451 GB). 12/12 rc=0; list GO_trinity-1-3_batch7_sp8_b3held.txt; check VERIFY_GO_b3held_sp8.md + Codex VERIFY2_GO_b3held_sp8_codex.md (12 GO).
- Removed: SAM3 masks rb11_r3598, lvhd6_r3438_n33{a,b}_h; lv_ap_1123/host_r3509/{cache/inputs/blobs,prep/videos} (20.6 GB); pb_flash_scb/shm/{kits,sam3_r3513,media/{dense_backbones,extracted_frames,frames_cache,vsibench_videos},norm_frames} (~10.4 GB RAM).
- Totals since 14:16Z: /scratch free 236 -> 325 GB (+89); /dev/shm used 179 -> 54 GB (-125).
