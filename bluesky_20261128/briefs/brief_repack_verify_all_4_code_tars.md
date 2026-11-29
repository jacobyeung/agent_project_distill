# Lane: `spatial_v2_v11/repack_verify_all_4_code_tars` — Verify All 4 GCS Code Tarballs with `zstd -dc | tar -t` & Cleanly Rebuild `vla_libero_s2_code_v1.tar.zst`

## Context
Orchard `JOB 177301` failed at 7 s unpacking `vla_libero_s2_code_v1.tar.zst` because the previous lane piped `tar`'s stderr into `zstd` (`2>&1`).

## Exact Tasks (30-Second Fix, ZERO Orchard Jobs, ZERO Code Edits, ZERO Deletions, ZERO Git!)
1. **Cleanly rebuild `vla_libero_s2_code_v1.tar.zst` from `/scratch/jjyeung/orch_home_distill`:**
   - Save the corrupt local copy as `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_s2_code_v1.tar.zst.prev_corrupt` (using `cp`, NO `rm`!).
   - Build `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_s2_code_v1.tar.zst` using `tar -C /scratch/jjyeung/orch_home_distill --exclude='__pycache__' --exclude='*.pyc' -cf - work_vla_libero_s2 | zstd -19 -o /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_s2_code_v1.tar.zst` (NEVER pipe `2>&1` into `zstd`!).
   - Verify `zstd -dc /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_s2_code_v1.tar.zst | tar -tf -` exits `0` and lists all expected `work_vla_libero_s2/*.py` and `orchard_vla_libero_s2_launch.sh` (including our fixed `geo_to_base.py` and `test_vla_libero_s2.py`).
   - Compute `sha256sum` -> `.sha256` and upload BOTH to `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst{,.sha256}` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
2. **Download-and-verify ALL 4 GCS code tarballs (`zstd -dc <file> | tar -tf - >/dev/null` AND `sha256sum -c`) into `/tmp/verify_4tars_$$/`:**
   - `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst`
   - `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst`
   - `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst`
   - `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst`
   If ANY of the other 3 fails `zstd -dc | tar -tf -`, cleanly rebuild and re-upload it too!
3. Write a 10-line verification table to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_verify_all_4_code_tars.md` and report back in `<= 10` lines.

## Hard Constraints
- **NEVER pipe `2>&1` into `zstd` or `tar`!**
- **ZERO Orchard/Slurm submissions, ZERO edits to `.py`/`.sh` files, ZERO deletions (`rm`, `rmdir`, `unlink`), ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
