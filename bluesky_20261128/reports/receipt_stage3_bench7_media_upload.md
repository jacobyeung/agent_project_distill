# Stage3 bench7 media upload receipt (2026-11-29)

Dest: gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/media/ (7,311,790,418 bytes, 8 objects)

| archive | bytes | sha256 |
|---|---|---|
| dsi_frames.tar | 116439040 | feb5ade8...0f71 |
| revsi_32frame.tar | 452997120 | b2972360...1976 |
| sti_bench_videos.tar | 1007104000 | ff07731e...5ee87 |
| vsibench_videos.tar | 5735249920 | c4a9b9bd...b748 |

Full hashes: watch/*.sha256 and the .sha256 sidecars in GCS. Streamed via watch/stream_pipe_throttled.py at 6.0 MB/s, zero disk staging, sequential. Note: gcloud's reported average 5.8-7.3 MiB/s is over its own wall time; the pacer capped the stdin stream at 6.0 MB/s.
