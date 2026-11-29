# Receipt: Orchard Stage-4a LIBERO 20-step FSDP2 smoke r3 — FAILED (no retry)

- Job `177303` (`a15_vla2_sm3`), submitted 2026-11-29T18:16:32Z, ran on `orchard-community-3`.
- `sacct`: `FAILED 1:0`, elapsed `00:03:56`, MaxRSS `217,740,720 KiB` (≈207.7 GiB of 512 GiB).
- Preflight passed: 0 active `advanced`/`general` jobs before submit; `174491`/`174492` untouched; no Stage-2 launch; no writes to Orchard `/project` or `/home`.
- Live-log mirror worked: `gs://cmu-gpucloud-jjyeung/orchard_live_logs/s4_vla2_smoke20_r3/job_177303.{out,err}` (26 / 425 lines). Local copies: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_s2_smoke20_r3/final.{out,err}`.

## What passed before the failure
- Both code tars SHA-256 verified on the node; `CODE_ROOT=/tmp/orch_177303/code`.
- Package preflight OK (`torch 2.6.0+cu124`, `transformers 5.3.0`, `depth_anything_3`, `spatial_v2.stage2_model`, `work_vla_libero_s2.geo_to_base`).
- Sealed bundle pulled from `gs://.../s3_v11_smoke10/consolidated_bundle`.
- Subset `d5_s0.json`: 50 episodes present in read-only Orchard LeRobot `libero_spatial_no_noops_1.0.0_lerobot`.
- Model init: `geo_to_base_mode=learned_se3 canonical_contact=True aligner_params=186651 sharding=fsdp2`.

## Root cause
The run failed while building the dataset, before training step 1. `work_vla_libero_s2/libero_contact_dataset.py:_read_mp4_frames` (line 737–752) decodes the LeRobot MP4s with `cv2.VideoCapture`. The LeRobot videos are **AV1**, and the FFmpeg bundled with `cv2 4.11.0` in `envs/e_sv` (avcodec 59.37) has only the hardware-accelerated `av1` decoder. It logs `Missing Sequence Header` / `Your platform doesn't support hardware accelerated AV1 decoding` / `Failed to get pixel format` and returns no frames. Rank 0 and rank 3 then raised `RuntimeError: Decoded 0 video frames from .../videos/chunk-000/observation.images.image/episode_000006.mp4` (`libero_contact_dataset.py:806` ← `:905` ← `train_spatial_v2_libero.py:945`).

A read-only check of the same env (`python -B`) shows `av 12.3.0` (PyAV) **has `libdav1d` and `libaom-av1`**. `torchcodec` is not installed.

## Not reached
FSDP2 FP32 verification, the 72/72 GatedDeltaNet check, `da3_metric_exported`, 20/20 training steps, sec/step, peak VRAM, 10k-step ETA, and the GCS export (`.../s4_vla2_smoke20_r3/vla_consolidated_bundle/`). No `run_summary.json`, `train_log.jsonl` or norm files exist.

## Fix options (code change needs a new code tar; not done here)
1. **Recommended:** in `_read_mp4_frames`, decode with PyAV, `av.open(path)` + `codec_context` = `libdav1d` (the env already has it), and keep the 0-frame fail-closed check. Add a one-episode decode test to the launcher preflight so this fails in seconds, not after ~3 min of model load.
2. Point the loader at the HDF5 copy (`/project/community/jjyeung/45e92888780e/data/hdf5/libero_spatial`, which exists), if the `d5_s0` subset IDs map to HDF5 demo IDs.
