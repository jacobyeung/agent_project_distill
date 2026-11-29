# Lane: `spatial_v2_v11/stage_bench7_media` — Stream-Upload Verified 7-Bench Eval Media (`~7.3 GB`) to GCS at `<= 6.0 MB/s`

## Goal
Stream-upload the 4 verified, lightweight official Spatial QA benchmark media archives (`~7.3 GB` total, well below Trinity's `30 GB` heavy-IO gate) directly to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/media/` with `.sha256` sidecars, strictly obeying Trinity's IO limits (`<= 6.0 MB/s` read + internet = `<= 12 MB/s` combined << `30 MB/s` cap; ZERO NFS writes; ZERO large staging on `trinity-2-18:/scratch`!).

## Exact Media Sources to Verify & Stream Sequentially (One At A Time, `<= 6.0 MB/s`)
1. **`dsi_frames.tar` (`~117 MB`):**
   - Source: `/data2/jjyeung/agent_project_data/dsi_mmsi_gt_subsets_20260924/dsi/frames`
   - First check `ls /data2/jjyeung/agent_project_data/dsi_mmsi_gt_subsets_20260924/dsi/frames | head -n 10` (NEVER run `du`/`find` on `/data2`!).
   - Stream directly from stdin (`tar -C /data2/jjyeung/agent_project_data/dsi_mmsi_gt_subsets_20260924/dsi -cf - frames`) through a tiny Python stdin rate-limiter (`6.0 MB/s`, `256 KiB` chunks, computing streaming SHA-256 on the fly!) straight into `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage cp - gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/media/dsi_frames.tar`, then upload `dsi_frames.tar.sha256`!
2. **`revsi_32frame.tar` (`~451 MB`):**
   - Source: `/data2/jjyeung/agent_project_data/external_benchmarks/revsi/32_frame`
   - Verify dir exists (`ls ... | head -n 10`), stream-upload at `<= 6.0 MB/s` with on-the-fly SHA-256 -> `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/media/revsi_32frame.tar` + `.sha256`.
3. **`sti_bench_videos.tar` (`~1.0 GB`):**
   - Source: `/data2/jjyeung/agent_project_data/external_benchmarks/sti_bench` (pack ONLY `videos_indoor_scannet`, `videos_outdoor_waymo`, `videos_desktop_omni6dpose`, and `qa.parquet` — first verify exact subdir names with `ls -la /data2/jjyeung/agent_project_data/external_benchmarks/sti_bench` and verify total size `< 3 GB`!).
   - Stream-upload at `<= 6.0 MB/s` with on-the-fly SHA-256 -> `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/media/sti_bench_videos.tar` + `.sha256`.
4. **`vsibench_videos.tar` (`5.73 GB`, 512 videos covering BOTH `VSI-5130` & `VSTI-450`!):**
   - Source: `/data2/jjyeung/agent_project_data/vsibench_videos`
   - Stream-upload at `<= 6.0 MB/s` (`~16 min`) with on-the-fly SHA-256 -> `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/media/vsibench_videos.tar` + `.sha256`.

## Crucial Implementation Detail (Zero Disk Copy, Exact Streaming SHA-256)
Write a small helper `/scratch/jjyeung/orch_home_distill/bluesky_20261128/watch/stream_pipe_throttled.py` (`~35 lines`) that reads stdin in `256 KiB` chunks, updates `hashlib.sha256()`, enforces strict `<= 6.0 MB/s` wall-clock pacing, writes to stdout (`gcloud storage cp - gs://...`), and writes the computed `<hex>  <name>\n` to a `--sha-out <path>` file on EOF! That gives:
- **ZERO** disk usage on `trinity-2-18:/scratch` (keeps `82 GB` free untouched!)
- **ZERO** writes to NFS `/data2`
- **Strictly `<= 6.0 MB/s`** NFS read + internet upload (`<= 12 MB/s` combined << `30 MB/s` cap)
- **Exact verified SHA-256** uploaded right after each archive completes!

## Final Verification & Receipt
- Run `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage ls -l gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/media/` and confirm all uploaded archives + `.sha256` files match expected sizes.
- Write receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_stage3_bench7_media_upload.md` and report back in <= 12 lines.

## Hard Constraints
- NEVER run `find`, `du`, `ls -R`, `grep -r`, or bare `rg` over `/home` or `/data*`.
- NEVER exceed `6.0 MB/s` streaming rate; upload all 4 sequentially (NEVER in parallel!).
- NEVER total > 10 GB uploaded; if any single source unexpectedly exceeds `7 GB`, STOP before uploading it and report exact size!
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- Stop immediately on any kill/hang without retry loops.
