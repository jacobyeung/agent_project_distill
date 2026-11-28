# Task: Verify `dyn4d shard00` Receipt & Scale Clean Train-Only `Point4D` Dynamic 4D Teachers to `shard01` (`300` Clips on Idle Orchard `1× H100 general`)

**Host / Compute:** Coordination on `trinity-2-28` (CPU ONLY — **NEVER touch any Trinity GPU**); extraction job on **Orchard `general` (`1× H100`)** ONLY (**NEVER touch Orchard `advanced` `176717`/`176727`**).
**Workspace:** `/scratch/jjyeung/orch_home_distill/work_dyn4d_train/` (reuse your existing audited scripts — **DO NOT edit `spatial_v2/`**).
**Hard Constraints:** Zero deletion (`rm_guard`), zero Git commands, zero broad NFS scans, zero `/data2`/`/home` writes, throttle Trinity `/data3` read & Orchard upload stream to `<= 6 MB/s`.

## Exact Steps
1. **Verify `shard00` Completion Receipt:**
   - Pull `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard00/SHARD_SUMMARY.json` (tiny 548 B file via `ssh orchard`) and confirm `100/100` clips succeeded with `0` errors (`2.25 GiB` verified archive).
2. **Build Clean Non-Overlapping `shard01` (`300` Real-World Dynamic Clips):**
   - Exclude ALL `100` clips/parent videos already used in `shard00` (`work_dyn4d_train/clean_dyn4d_train_manifest.jsonl`)!
   - Select **`150` NEW strict parent-video-disjoint `Ego4D v1 train` clips** (from the remaining `162` clean train clips) + **`150` NEW `Argoverse-2 Sensor train` logs** (from the remaining `650` clean train logs) = **`300` brand-new dynamic clips** (`9,600` dense 4D frames, bringing total to **`400` clips / `12,800` 4D frames**!).
   - Run `audit_manifest_and_canaries.py` on `shard01` confirming **`0/300` blocked hits**, `0` overlap with `shard00`, `0` VQ3D overlap, `0` AV2 val/test overlap, and `100%` positive/negative canary pass!
   - Pack `shard01_inputs.tar` (`~1.9 GB`) with throttled `/data3` read (`<= 6 MB/s`) and stream-upload (`stream_throttled.py` @ `<= 6 MB/s`) to `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_inputs_v1/shard01_inputs.tar` + manifest!
3. **Launch `shard01` on Idle Orchard `1× H100 general` (`--time=03:00:00`, opaque job name `a15_cot_ap4d11`):**
   - Reuse the exact verified `176715` recipe (`orchard-community-4` or any `general` node, `--cpus-per-task=2 --mem=64G`, `/tmp` staging + `SHA256` checks + inline schema validation + EXIT-trap GCS upload to `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard01/`).
   - Verify the job starts cleanly, passes weight/input SHA256 checks, and completes its first `>=5` inline-validated `.npz` clips (`0` errors) before writing your report!
4. **Update Report:** Append `shard00` verified summary + `shard01` audit & live job verification to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/result_dyn4d_train_extract.md`.
