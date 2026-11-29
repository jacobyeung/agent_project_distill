# Receipt: Stage-2 GCS Upload (`stage2_data_v1`) + `/data2` Winner Backup

- **Lane:** `spatial_v2_v11/gcs_upload_resume`
- **Completed:** `2026-11-29T12:25:10Z` (executed directly on `trinity-2-28`, `CUDA_VISIBLE_DEVICES=""`)
- **GCS Bucket:** `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/`
- **Total GCS Objects:** `18` objects (`9` assets + `9` `.sha256` sidecars), `14,729,838,430` bytes (`13.72 GiB`)
- **Log on `trinity-2-28`:** `/scratch/jjyeung/stage2_gcs_pack/resume_upload.log`

## Newly Uploaded GCS Objects (<= 7.0 MB/s sequential throttle)

| File | Bytes | SHA-256 | Avg Rate | Completed (UTC) |
|---|---:|---|---|---|
| `da3_deps.tar.zst` | `6,071` | `031db8de0ae9a793122a312e2baee192dfec8a3f755cb65f61a298a95be42f50` | <1s | `2026-11-29T11:44:23Z` |
| `k1_stage2_bundle.tar` | `6,960,517,120` | `069d04a0c9000ab9f22ee8e2a35821ae7800a34f07bc658d7b64ee99d46baa04` | `6.8 MiB/s` | `2026-11-29T12:04:17Z` |
| `da3_nested_weights.tar` | `6,759,567,360` | `c3a2121f0fe4cda9a10800b28f0f350f6d71a89c59dd547680680321ade99ef3` | `6.8 MiB/s` | `2026-11-29T12:20:25Z` |

## Complete Verified GCS Inventory (`18` objects)

| Object | Bytes |
|---|---:|
| `arm_c_v5_ckpt_best.pt` (+ `.sha256`, `88` B) | `551,409,611` |
| `da3_deps.tar.zst` (+ `.sha256`, `83` B) | `6,071` |
| `da3_nested_weights.tar` (+ `.sha256`, `89` B) | `6,759,567,360` |
| `da3_src.tar.zst` (+ `.sha256`, `82` B) | `310,956` |
| `e05_v2_all_verified.jsonl` (+ `.sha256`, `92` B) | `24,126,327` |
| `hab_multifov_train.tar.zst` (+ `.sha256`, `93` B) | `250,902,233` |
| `k1_stage2_bundle.tar` (+ `.sha256`, `87` B) | `6,960,517,120` |
| `qmg_ab640_best_ckpt.pt` (+ `.sha256`, `89` B) | `179,305,355` |
| `stage1b_mask_targets.tar.zst` (+ `.sha256`, `95` B) | `3,692,599` |

## `/data2` Winner Checkpoint Backup (`rsync --bwlimit=4000 --checksum`, post-GCS)

- **Directory:** `/data2/jjyeung/agent_project_data/spatial_v2_winners/`
- **Manifest:** `/data2/jjyeung/agent_project_data/spatial_v2_winners/SHA256SUMS.txt`
- `arm_c_v5_ckpt_best.pt`: `551,409,611` bytes, destination SHA-256 verified (throttled read `<= 7.0 MB/s`) = `b79d4eee8f88b083a18fc5a1a66410d41560c6cf7c355631a07a09a21e221c7f`
- `qmg_ab640_best_ckpt.pt`: `179,305,355` bytes, destination SHA-256 verified (throttled read `<= 7.0 MB/s`) = `4cf2282b505ae6b6ed565000eb4ed128e0fd129ec9943a28ad7a1b4abb106182`
