# Lane: `spatial_v2_v11/stage3_media_audit` — Check Existing GCS Media, Verify `dev_twins` Room Coverage in K1, and Measure 7-Bench Media Sizes

## Context
Stage-2 (`JOB_ID=177075`) is training on Orchard (~3.3 hr left). We already staged the 5 verified JSONLs + `Hab90` `.npz` in `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/`. Before Stage-3 finishes, we need to know:
1. Whether VSI/VSTI/ReVSI/DSI frames or videos ALREADY live in existing GCS prefixes (`gs://cmu-gpucloud-jjyeung/orchard_next/frames/`, `orchard_data_20261103/final_v3/`, `a15_stage/`, `q7/`, `q8/`, `q9/`, `q10/`, `rp/`, `mp3d_e0/`).
2. Whether all 28 unseen `dev_twins` rooms (`trinity-2-28:/scratch/jjyeung/stage3_eval_assets/dev_twins.jsonl`) have their RGB frames inside `k1_stage2_bundle.tar` (already in GCS!) or need a separate small `dev_twins_frames.tar` (`< 2 GB`) uploaded to GCS!
3. Exact sizes of the 7 benchmark media sources (WITHOUT running `du` on NFS `/data*` — use `ls -l` on single dirs or sample-count / local `/scratch` sizes!) so we know whether total 7-bench media to upload is `< 30 GB` (can upload directly at `<= 7.0 MB/s`) or `> 30 GB` (needs user approval!).
4. Check `/home/jjyeung/agent_project/agent/evaluation/` and `/home/jjyeung/agent_project/agent/docs/` (depth 1!) + `trinity-2-23:/scratch/jjyeung/` (if reachable — stop without retry if SSH hangs!) for any non-`0-13` copy of `R0-dev`, `resti_clean` lineage exclusions, `egoexo4d` gold, or `hd_epic` gold (`128` vs `152`). NEVER SSH to `trinity-0-13` (already known timed out!).

## Exact Tasks
1. List `gs://cmu-gpucloud-jjyeung/{orchard_next/frames,orchard_data_20261103/final_v3,a15_stage,rp}` using `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage ls` (top-level only, `< 10 s`).
2. On `trinity-2-28.ib` (local `/scratch`, zero NFS!):
   - Compare unique `scene_id`/`room_id` in `/scratch/jjyeung/stage3_eval_assets/dev_twins.jsonl` against the room dirs inside `/scratch/jjyeung/stage2_gcs_pack/k1_tree/frames/` (or `tar -tf /scratch/jjyeung/stage2_gcs_pack/k1_stage2_bundle.tar`!).
   - If `dev_twins` rooms are missing from `k1_stage2_bundle.tar`, check if they live in `trinity-2-28:/scratch/jjyeung/k1_frames/` and compute exact size of ONLY those 28 rooms!
   - Also check `revsi/32_frame` (reported `451 MB`) and `sti_bench` videos (`1.0 GB`): if `< 2 GB` combined, pack/upload `revsi_32frame.tar.zst` to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/media/` at `<= 7.0 MB/s` (and `dev_twins_frames.tar` ONLY if `< 2 GB` and missing from `k1_stage2_bundle.tar`). NEVER transfer > 5 GB total in this lane!
3. Inspect exact single-dir `ls -l` (NO `du`, NO `find`, NO `ls -R` on NFS!) on `/data2/jjyeung/agent_project_data/vsibench_videos` (count files & sum `ls -l` byte column!) and `/data2/jjyeung/agent_project_data/dsi_mmsi_gt_subsets_20260924/dsi/` (depth 1) to get exact byte totals cleanly!
4. Check `/home/jjyeung/agent_project/agent/evaluation/` (depth 1) and `/home/jjyeung/agent_project/agent/docs/` (depth 1) for any canonical `hd_epic` (128 vs 152), `resti` exclusions, `egoexo4d`, or `R0-dev` references.
5. Write a concise receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_stage3_media_audit.md` and report back in <= 15 lines.

## Hard Constraints
- NEVER SSH to `trinity-0-13`.
- NEVER run `find`, `du`, `ls -R`, `grep -r`, or bare `rg` over `/home` or `/data*`.
- NEVER upload > 5 GB total; outbound internet strictly `<= 7.0 MB/s` (`stream_throttled.py`).
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER edit `.py` or `.sh` files in `spatial_v2/`.
