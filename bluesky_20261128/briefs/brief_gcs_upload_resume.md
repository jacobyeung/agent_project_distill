# Lane: `spatial_v2_v11/gcs_upload_resume` — Resume Stage-2 GCS Upload on `trinity-2-28` + Backup Winners to `/data2`

## Goal
Complete the remaining Stage-2 asset uploads to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/` directly from `trinity-2-28` (NEVER copying large files to `trinity-2-18`), AND back up the two small winning checkpoints (`arm_c_v5_ckpt_best.pt`, `qmg_ab640_best_ckpt.pt`) to `/data2/jjyeung/agent_project_data/spatial_v2_winners/`.

## Current Verified GCS State (`gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/`)
Already uploaded WITH `.sha256` (DO NOT re-upload):
- `e05_v2_all_verified.jsonl` (`24,126,327` bytes)
- `stage1b_mask_targets.tar.zst` (`3,692,599` bytes)
- `hab_multifov_train.tar.zst` (`250,902,233` bytes)
- `da3_src.tar.zst` (`310,956` bytes)
- `qmg_ab640_best_ckpt.pt` (`179,305,355` bytes)
- `arm_c_v5_ckpt_best.pt` (`551,409,611` bytes)

## Required Deliverables (Execute via Batched SSH on `trinity-2-28.ib`)
1. **Pack & upload `da3_deps.tar.zst` + `.sha256` FIRST (~100 KB):**
   - On `trinity-2-28`, verify `/scratch/jjyeung/geo_bakeoff_kit/runtime/site/addict` exists (check its size; should be `< 2 MB`), tar+zstd it into `/scratch/jjyeung/stage2_gcs_pack/da3_deps.tar.zst` with `tar -C /scratch/jjyeung/geo_bakeoff_kit/runtime/site -cf - addict | zstd -T4 -3 -o /scratch/jjyeung/stage2_gcs_pack/da3_deps.tar.zst`, compute `sha256sum`, and upload both `da3_deps.tar.zst` and `da3_deps.tar.zst.sha256` to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/` using `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
2. **Resume `k1_stage2_bundle.tar` (6.5 GB, ALREADY at `/scratch/jjyeung/stage2_gcs_pack/k1_stage2_bundle.tar`) + `.sha256`:**
   - Verify its SHA-256 matches `069d04a0c9000ab9f22ee8e2a35821ae7800a34f07bc658d7b64ee99d46baa04` (from `upload.log`).
   - Upload via `python3 /scratch/jjyeung/orch_home_distill/work_dyn4d_train/stream_throttled.py /scratch/jjyeung/stage2_gcs_pack/k1_stage2_bundle.tar 7.0 | /scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage cp - gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/k1_stage2_bundle.tar` (strictly `<= 7.0 MB/s` steady rate so outbound internet never exceeds Trinity's 8 MB/s cap!).
   - Upload `k1_stage2_bundle.tar.sha256` immediately after the tar succeeds.
3. **Pack & upload `da3_nested_weights.tar` (~6.3 GB from `/scratch/jjyeung/geo_bakeoff_kit/assets/da3`) + `.sha256`:**
   - First check `ls -la /scratch/jjyeung/geo_bakeoff_kit/assets/da3` and `du -sh /scratch/jjyeung/geo_bakeoff_kit/assets/da3`.
   - Pack uncompressed tar into `/scratch/jjyeung/stage2_gcs_pack/da3_nested_weights.tar` (`tar -C /scratch/jjyeung/geo_bakeoff_kit/assets -cf /scratch/jjyeung/stage2_gcs_pack/da3_nested_weights.tar da3`), compute `sha256sum`, and stream-upload at `7.0` MB/s via `stream_throttled.py` + upload `.sha256`.
   - Note: `k1_stage2_bundle.tar` (~16.5 min) + `da3_nested_weights.tar` (~15 min) = ~32 min total. Run sequentially so total outbound internet never exceeds `7.0 MB/s`.
4. **Backup the two small winner checkpoints to `/data2` (AFTER the GCS uploads finish, so IO stays well below Trinity's 30 MB/s combined cap):**
   - On `trinity-2-28`, `mkdir -p /data2/jjyeung/agent_project_data/spatial_v2_winners`.
   - Copy ONLY these two files with `rsync --bwlimit=4000 --checksum`:
     - `/scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/v5/ckpt_best.pt` -> `/data2/jjyeung/agent_project_data/spatial_v2_winners/arm_c_v5_ckpt_best.pt` (verify SHA-256 `b79d4eee8f88b083a18fc5a1a66410d41560c6cf7c355631a07a09a21e221c7f`)
     - `/scratch/jjyeung/orch_home_distill/work_qwen_micro_grounder/runs/ab_640_premerge_lora_last2/best_ckpt.pt` -> `/data2/jjyeung/agent_project_data/spatial_v2_winners/qmg_ab640_best_ckpt.pt` (verify SHA-256 `4cf2282b505ae6b6ed565000eb4ed128e0fd129ec9943a28ad7a1b4abb106182`)
   - Write a `SHA256SUMS.txt` manifest in `/data2/jjyeung/agent_project_data/spatial_v2_winners/`.
5. **Final Verification:**
   - Run `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage ls -l gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/` and confirm all 9 data/asset files + 9 `.sha256` files = 18 objects are present with expected sizes.
   - Write a concise receipt file at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_stage2_gcs_upload_v1.md` and report back in <= 15 lines.

## Hard Constraints
- NEVER run `rm`, `rmdir`, `unlink`, `shutil.rmtree`, `git clean`, or any file deletion.
- NEVER run any Git commands.
- NEVER touch `mgaur`'s GPU jobs on `trinity-2-28` (`CUDA_VISIBLE_DEVICES=""`).
- NEVER copy large files (>50 MB) to `trinity-2-18:/scratch` (only 82 GB free).
- NEVER exceed `7.0 MB/s` internet upload or `4000 KB/s` `/data2` rsync write; run them sequentially.
- Stop immediately if any command hangs or gets killed; report exact error without retry loops.
