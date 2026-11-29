# Lane: `spatial_v2_v11/fix_vla_av1_pyav` — Use PyAV (`libdav1d`) for AV1 LeRobot Videos in `work_vla_libero_s2/libero_contact_dataset.py`

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_vla_libero_s2_smoke20_r3.md`.
Orchard `JOB 177303` passed live-log mirroring, SHA-256 checks, import preflight, 43 GB Stage-3 bundle pull, `d5_s0` subset check (50 eps), AND **FSDP2 `torch 2.6` wrapping (`geo_to_base=learned_se3`, `canonical_contact=True`, `MaxRSS 208/512 GiB`)**, then failed on episode video decode because Orchard's LIBERO LeRobot `.mp4` videos are **AV1-encoded**, which OpenCV 4.11 (`e_sv`) returns 0 frames for, whereas PyAV (`av` 12.3 in `e_sv`) includes `libdav1d` + `libaom-av1` software decoders!

## Exact Tasks (ZERO Touch to `spatial_v2/` or `work_nav_e2e_vla/`, ZERO Orchard Jobs, ZERO Git, ZERO Deletions!)
1. **Fix `_read_mp4_frames` in `work_vla_libero_s2/libero_contact_dataset.py`:**
   - Read `work_vla_libero_s2/libero_contact_dataset.py` around `_read_mp4_frames` (and any other `cv2.VideoCapture` call sites in `work_vla_libero_s2/`!).
   - Update `_read_mp4_frames` to decode with PyAV (`import av`, `container.decode(video=0)`, `frame.to_ndarray(format="rgb24")`) FIRST when `av` is importable (falling back to OpenCV `cv2.VideoCapture` + BGR->RGB if `av` is missing or raises, and keeping the strict `if not frames: raise RuntimeError(...)` fail-closed guard!).
   - Also check `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh` preflight: verify `import av` alongside `torch, transformers, addict, depth_anything_3, spatial_v2.stage2_model, work_vla_libero_s2.geo_to_base` AND when `${LIBERO_DATA_DIR}` is an Orchard LeRobot dir, run a fast 1-second 1-video `_read_mp4_frames` decode preflight on the first subset episode BEFORE pulling the 43 GB bundle!
2. **Add unit test in `work_vla_libero_s2/test_vla_libero_s2.py`:**
   - Test `_read_mp4_frames` with a mocked/real PyAV decode path AND verify fallback + fail-closed `RuntimeError` on 0 frames (also run `bash -n work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`).
3. **Sync to `trinity-2-28.ib` & Run Dual-Env CPU Pytest:**
   - Sync edited `work_vla_libero_s2/` files to `trinity-2-28.ib:/scratch/jjyeung/orch_home_distill/work_vla_libero_s2/` (verify `md5sum`).
   - Run `work_vla_libero_s2/test_vla_libero_s2.py` (`CUDA_VISIBLE_DEVICES=""`) under BOTH `p1cpu` (`5.12.1`) and `tf530` (`5.3.0`).
4. **Cleanly Rebuild, Verify (`zstd -dc | tar -tf -`), & Upload `vla_libero_s2_code_v1.tar.zst` + `.sha256`:**
   - **NEVER pipe `2>&1` into `zstd` or `tar`!** Write to `.new`, verify `zstd -dc ... | tar -tf -` exits `0`, `cp -n` old tar to `*.prev_m6`, `mv` `.new` into place, compute `.sha256`, upload to `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst{,.sha256}` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, AND re-download to `/tmp/verify_vla_tar_$$` to verify `sha256sum -c` AND `zstd -dc | tar -tf -`!
5. Write a concise 10-line receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_vla_av1_pyav.md` and report back in `<= 10` lines.

## Hard Constraints
- **DO NOT touch `spatial_v2/` or `work_nav_e2e_vla/` or their GCS tarballs.**
- **ZERO Orchard/Slurm submissions, ZERO GPU use on `2-28`, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
