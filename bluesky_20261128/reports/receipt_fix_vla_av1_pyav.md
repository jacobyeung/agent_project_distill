# receipt_fix_vla_av1_pyav (2026-11-29)
1. `_read_mp4_frames` in work_vla_libero_s2/libero_contact_dataset.py now tries PyAV (rgb24, libdav1d) first, falls back to cv2 (BGR->RGB) on error or 0 frames, and still raises RuntimeError on 0 frames. These are the only cv2 call sites in work_vla_libero_s2/.
2. orchard_vla_libero_s2_launch.sh: `av` added to the import preflight. A new video-decode preflight decodes the first subset episode's agent video with `_read_mp4_frames`, after the subset check, only when LIBERO_DATA_DIR/videos exists. `bash -n` OK.
3. Preflight ordering: the 43 GB pull is the sealed bundle (step 3), which precedes the LIBERO step. Only the import preflight (with `av`) runs before it. The decode preflight runs before training and before any GCS_LIBERO_TAR pull is skipped for the Orchard LeRobot dir, but after the bundle pull.
4. test_vla_libero_s2.py: two new tests (mocked pyav-first / cv2 fallback / fail-closed, and a real PyAV mpeg4 roundtrip). No AV1 file was tested.
5. Synced to trinity-2-28.ib, md5 matched. CPU pytest (CUDA_VISIBLE_DEVICES=""): p1cpu 5.12.1 10 passed, tf530 5.3.0 10 passed. Logs: 2-28:/scratch/jjyeung/fix_vla_av1_20261129/{p1cpu,tf530}.log.
6. Tar rebuilt at /scratch/jjyeung/fix_carbon_repack/vla_libero_s2_code_v1.tar.zst (old kept as *.prev_m6). `zstd -dc | tar -tf -` exit 0.
7. New sha256 80963f24ac89e98f9b6530356db550fbbf5427719895dcaf466fa96ed20baaf2.
8. Uploaded to gs://cmu-gpucloud-jjyeung/vla_libero/code/ with gcloud_orchard.sh. Re-download to /tmp/verify_vla_tar_*: sha256sum -c OK and tar listing OK.
9. Not touched: spatial_v2/, work_nav_e2e_vla/, Orchard, git, deletions, GPU.
