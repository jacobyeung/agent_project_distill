# Lane: `spatial_v2_v11/stage_train_cal_dev_eval_assets` — Package & GCS-Verify `r2rce_train_cal_dev_eval_assets.tar.zst` (`5` Excluded Scenes, `84` Episodes)

## Goal
Package the 5 held-out `train_cal_dev` MP3D scenes (`1LXtFkjw3qL`, `5q7pvUzZiYa`, `7y3sRwLe3Va`, `VFuaQ6m2Qom`, `VLzqgDo317F`) + R2R-CE `train` episode refs + `navrun` code into `r2rce_train_cal_dev_eval_assets.tar.zst` (+ `.sha256`) matching the exact layout of `r2rce_val_unseen_eval_assets.tar.zst` (`f9790a17...`), and upload/verify it on GCS under `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval_assets/` so Orchard `eval_nav` can run leak-free closed-loop `train_cal_dev` verification & STOP calibration!

## Exact Procedure (CPU only on `trinity-2-28` -> single-stream upload to GCS)
1. **Inspect existing val_unseen eval-assets layout & build script:**
   - Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_build_orchard_nav_habitat_eval.md` (exact directory layout inside `r2rce_val_unseen_eval_assets.tar.zst` — e.g., `navrun/`, `navrun_inputs/data/r2r/train/`, `navrun_inputs/scenes/mp3d/<scene>/`, etc.).
   - Check `/scratch/jjyeung/preserved_20261128/b15_vla/` on `trinity-2-28` (exact paths only — NO broad NFS scans!).
2. **Stage & Pack `r2rce_train_cal_dev_eval_assets.tar.zst` cleanly on `trinity-2-28` `/scratch`:**
   - Include:
     - `navrun/` code (identical to `r2rce_val_unseen_eval_assets.tar.zst`, NO `__pycache__` or `.pyc`)
     - `navrun_inputs/data/r2r/train/train.json.gz` (and `train_gt.json.gz` if needed by `navrun.episodes.load_split("train", ...)`)
     - ONLY the exact 5 `train_cal_dev` MP3D scene dirs (`1LXtFkjw3qL`, `5q7pvUzZiYa`, `7y3sRwLe3Va`, `VFuaQ6m2Qom`, `VLzqgDo317F`) — verify ZERO `val_unseen` scenes and ZERO of the 56 training scenes are included!
   - Pack with `--numeric-owner --owner=0 --group=0` and `zstd -3 -T4` (NEVER pipe `2>&1` into `zstd`/`tar`!) into `/scratch/jjyeung/stage_train_cal_dev_20261130/r2rce_train_cal_dev_eval_assets.tar.zst` + `.sha256` (exact filename only in `.sha256`).
   - Verify locally: `zstd -dc ... | tar -tf -` (rc 0/0), extract to `/tmp/verify_train_cal_dev_local/`, and run a quick `nav_habitat024` Python check loading `load_split("train", R2R)` and confirming all `84` `train_cal_dev` episodes resolve to existing `.glb` scene files under the extracted root!
3. **Upload Single-Stream & Re-Download Verify on GCS (using ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`):**
   - Upload to `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval_assets/r2rce_train_cal_dev_eval_assets.tar.zst` and `.sha256` (single-stream: `CLOUDSDK_STORAGE_PARALLEL_COMPOSITE_UPLOAD_ENABLED=False`; wait — if running from `trinity-2-18` or `trinity-2-28`, note `gcloud_orchard.sh` is on `trinity-2-18` `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`! Copy the single `~400 MB` `.tar.zst` archive + `.sha256` from `trinity-2-28` to `trinity-2-18:/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/eval_assets_caldev/` via compute-node `.ib` pipe or `scp` — zero NFS IO — and upload from `trinity-2-18` using `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`!).
   - Re-download to `/tmp/verify_caldev_gcs/`, verify `sha256sum -c` OK and `zstd -dc | tar -tf -` rc 0/0!
4. **Write Receipt:**
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_stage_train_cal_dev_eval_assets.md` with exact byte size, `sha256`, entry count, all 5 scenes verified, `84/84` episodes resolved, and GCS verification proof. Return a concise `<= 12`-line summary.

## Hard Constraints
- **DO NOT touch or overwrite `r2rce_val_unseen_eval_assets.tar.zst` or any other existing GCS object!**
- **ZERO deletions (`rm`, `rmdir`, `unlink`, `shutil.rmtree`), ZERO Git, ZERO Slurm, ZERO GPU, ZERO writes to `/home` or `/data*`.**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`** for GCS commands.
