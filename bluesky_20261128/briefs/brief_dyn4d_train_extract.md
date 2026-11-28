# Task: Discover Clean Train-Only Dynamic 4D Video Sources & Launch First `Point4D` Teacher Extraction Shard on Idle Orchard `1× H100 general`

**Host / Compute:** Coordination on `trinity-2-28` (CPU ONLY — **NEVER touch any Trinity GPU**); extraction job on **Orchard `general` (`1× H100`)** ONLY (NEVER touch Orchard `advanced` `4× H100`, which is running `Test L B0`).
**Workspace:** `/scratch/jjyeung/orch_home_distill/work_dyn4d_train/` (DO NOT edit `/scratch/jjyeung/orch_home_distill/spatial_v2/` — another worker is closing `G0` there).
**Hard Constraints:** Zero deletion (`rm_guard`), zero Git commands, zero broad NFS scans, zero `/data2`/`/home` writes; obey 30 MB/s Trinity IO cap (do NOT pull >30 GB across Trinity — inspect GCS bucket & Orchard directly!).

## Context & Goal
`Astra 6.2` (`bluesky_20261128/reports/astra62_e2e_master_plan_20261128.md` line 60 & 68) noted:
- The existing `OSI-150` and `STI/ReSTI-369` `Point4D` stores on Trinity are **eval/schema fixtures**, NOT training data!
- For `Spatial-V2` Stage-2 (`20%` clean dynamic tracks mix, `has_4d_teacher=True`), we need **strictly train-only dynamic RGB videos** with `0` overlap against ALL blocked eval sets (`VSTI-450`, `ReSTI/STI` `150` ScanNet + `100` Waymo + `119` Omni6D, `OSI-150`, `DSI-1000`, `Ego-Exo4D` `41` eval takes, `HD-EPIC` `128` rows / `12` subject IDs, `BENCH_v2`, `K1-heldout`, `R0_dev`, `R0_rl`, `dev-S1`, `withheld-80`, LIBERO/+Cam test, R2R-CE val/test).
- **Orchard `general` (`1× H100`) is currently IDLE**, and `spatial_v2/orchard_extract_4d_teachers.sh` was already dry-run verified (`result_dynamic_4d_prep.md`).

## Exact Deliverables
1. **Bounded Inventory of Clean Train-Only Dynamic Videos Already Available on GCS (`gs://cmu-gpucloud-jjyeung`) and Orchard:**
   - Check GCS prefixes (`gcloud storage ls gs://cmu-gpucloud-jjyeung/` and bounded 1-level subdirs) and Orchard `/project/community/jjyeung` or known `/scratch` directories (e.g., non-eval `Ego-Exo4D` takes, non-eval `HD-EPIC` recordings/subjects, `Ego4D`, `ScanNet` non-`scene0000..0149` / non-VSI/VSTI rooms, `LIBERO` train demos, `Droid`/`Bridge`/`Kinetics`/`SSv2`/`Waymo` train segments, `Kubric`/`PointOdyssey`/`DynamicReplica`/`ADT`, etc.).
   - Check `spatial_v2/orchard_extract_4d_teachers.sh` and `spatial_v2/dynamic_4d_schema.py` (read-only!) to verify exact input format and `Dynamic4DExclusionGuard` behavior.
2. **Build Audited Train-Only Manifest (`work_dyn4d_train/clean_dyn4d_train_manifest.jsonl`):**
   - Pass EVERY candidate clip through `Dynamic4DExclusionGuard` (plus explicit negative/positive canary check!) verifying **`0` blocked hits** and recording `source_dataset`, `video_id`, `subject_id`/`scene_id`, `uri`, `num_frames`, `fps`, `split_guard_sha256`.
   - If clean dynamic videos exist directly on GCS (or can be staged cleanly on Orchard `/tmp` without blowing Trinity 30 MB/s IO), prepare a clean **50-to-200 clip pilot shard** for **Orchard `general` (`1× H100`)**!
3. **Launch First Extraction Job on Orchard `general` (`1× H100`) — IF Clean Train Dynamic Videos Exist on GCS/Orchard:**
   - Check `squeue -u jjyeung` on Orchard first to verify `general` `1× H100` is idle (and NEVER touch `advanced` jobs `176687`/`176693`/`176694`).
   - Use opaque Slurm job name (`a15_cot_ap4d<4alnum>`), stage all weights/caches on node-local `/tmp` (`≥250 GiB` free), stream finished `.tar.zst` 32f `Point4D` teacher stores to `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard00/`, and verify the job actually starts and produces finite validated `.npz` stores!
   - If NO clean train-only dynamic videos exist on GCS/Orchard yet (only eval sets), DO NOT leak eval videos or download >30 GB unapproved — instead report the exact verified inventory and the smallest cleanest public/GCS dynamic dataset option (e.g. `<10 GB` train split of `DynamicReplica` / `PointOdyssey` / `ADT` / non-eval `Ego-Exo4D` / `LIBERO` train trajectories) so the orchestrator can approve/launch immediately.
4. **Write Report:**
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_dyn4d_train_extract.md` with exact inventory, zero-leak canary receipts, Slurm job ID / shard metrics (if launched), and next steps.
