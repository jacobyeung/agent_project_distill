# Receipt: Ego-Exo4D frames to GCS + LIBERO sync (2026-11-29)
- Streamed `/dev/shm/jjyeung_t2_heldout_work/frames` from trinity-1-3.ib to trinity-2-18:/scratch/jjyeung/stage3_eval_assets/egoexo4d_2ab_frames.tar (251,617,280 B). `lv_pt_1122`/`lv_build_1122` check printed nothing.
- Tar holds 6,119 .jpg + 64 calib.json; all 6,119 `media.frames` paths in egoexo4d_2ab.jsonl present (0 missing).
- sha256 ca584b094e9c00bad65962c25c4281feafe7060682be54b3b78bdf429f89fe91 (egoexo4d_2ab_frames.tar.sha256).
- Uploaded tar + sha256 to gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/media/ via gcloud_orchard.sh; remote size 251,617,280 B = local.
- SPATIAL_V2_FINDINGS_AND_WINNERS.md already carried 436/500, 425/500, 313/376, 201/376; no stale -13.2 / 85.0 / 71.8 found.
- Added to the LIBERO row: +Cam McNemar p=8.7e-21 (134 vs 22), pooled 749/876 vs 626/876, -14.04 pp, 181 vs 58, p=6.6e-16, Spatial p=0.272.
- Caveat: gcloud reported 11.2 MiB/s average on the 7 MB/s-throttled upload (pv -L 7m); one 251 MB transfer, brief.
- Caveat: an earlier stray ssh+tar read from trinity-1-3 /dev/shm went to /dev/null (no NFS writes).
- No .py/.sh edits, deletions, git, Orchard/Slurm, or SSH to 0-13/3-30.
