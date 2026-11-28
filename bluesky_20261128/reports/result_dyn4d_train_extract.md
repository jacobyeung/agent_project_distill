# Clean Train-Only Dynamic 4D Video Inventory, Zero-Leak Manifest & Orchard `Point4D` Shard-00 Launch

**Date:** `2026-11-28` | **Lane:** `bluesky28/discover_dyn4d_train` | **Coordination Host:** `trinity-2-28` (CPU only, 0 Trinity GPUs touched) | **Extraction Compute:** Orchard `general` (`1× H100`, Slurm Job `176708`, `a15_cot_ap4d01`, `orchard-community-0`)

---

## 1. Bounded Inventory of Dynamic Video Assets (GCS, Orchard, Trinity `/data3/shared`, Open HuggingFace)

All checks used single-level bounded directory listings (`0` broad NFS scans, `0` deletions, `0` edits to `spatial_v2/`, `0` writes to `/data2` or `/home`).

| Source / Location | Exact Path / URI | Volume & Format | Eval-Leak / Domain Verdict | Action Taken |
|---|---|---|---|---|
| **GCS `gs://cmu-gpucloud-jjyeung/ae/`** | `b2__...point4d_final.pt` (`5.80 GB`), `b5__...any4d_4v_combined.pth` (`7.73 GB`), `b5__...moge_vitl_model.pt` (`1.26 GB`), `b3__...dense96_inputs_v1.tar` (`0.84 GB`) | 4D teacher weights + `OSI`/`STI` eval fixture inputs | Weights clean (`sha256: dacdabdd...`); `dense96_inputs_v1.tar` is **BLOCKED eval** (`OSI`/`STI`) | Pulled `point4d_final.pt` from GCS to Orchard `/tmp` |
| **GCS `orchard_data_20261103/`, `orchard_next/`, `aws_return/`** | `orchard_next/frames/{S1..S4A}`, `orchard_data/renders_*`, `aws_return/p/*.tar` | Static indoor rooms (ScanNet/ARKit/ProcTHOR/Hypersim) | Static scenes only (no moving 3D objects) | Excluded from dynamic 4D mix |
| **Orchard `/project/community/jjyeung/newbench_dyn4d/`** | `weights/{point4d,mapanything}`, `code_v2/`, `upstream/{Point4D,producer}`, `sources/{dinov2,map-anything}`, `pydeps/` | Complete pinned offline `Point4D + MapAnything + Gravity` stack (`17.0 s/clip` on `1× H100`); `dense96_inputs_v{1,2}` are eval `OSI`/`STI` | Producer code & weights clean; `dense96_inputs` **BLOCKED eval** | Reused pinned offline stack on Orchard `general` |
| **Orchard `/project/community/jjyeung/45e92888780e/data/lerobot/`** | `libero_{goal,object,10,spatial}_no_noops_1.0.0_lerobot` | `428` Goal, `454` Object, `379` LIBERO-10, `432` Spatial (`256×256` AV1 MP4, 20 fps) | `libero_spatial` **BLOCKED** (downstream VLA eval); `Goal/Object/10` **QUARANTINED** (same MuJoCo Franka tabletop renderer — avoided to keep LIBERO-Spatial transfer strictly zero-domain-leak) | Not used in Stage-2 pretraining |
| **Trinity `/data3/shared/datasets/EGO4D/v1/clips/`** | `1,723` real-world egocentric MP4 clips + `v1/annotations/` + `ego4d.json` | **`212` strict parent-video-disjoint `train`-only clips** (`1920×1440` / HD, 30 fps) after excluding all `val`/`test`/`vq_train`/`vq_val` clips & parent videos | **CLEAN TRAIN-ONLY** (`0` overlap with Ego-Exo4D, HD-EPIC, VQ3D, VSI/VSTI/ReSTI/OSI/DSI) | **SELECTED (`50` clips in `shard00`)** |
| **Trinity `/data3/shared/datasets/ArgoVerse2/Sensor/train/`** | `700` `train/` logs (`val=150`, `test=150`, `0` overlap); `stereo_front_left` `2048×1550` 20 Hz JPGs + SE(3)/calib | **`700` strict `train`-only** multi-agent outdoor driving logs (`319` frames/log) | **CLEAN TRAIN-ONLY** (`0` overlap with `ReSTI-Waymo` or any eval set) | **SELECTED (`50` clips in `shard00`)** |
| **Trinity `/data3/shared/datasets/{KITTI,nuscenes,tapvid_davis,waymo-sceneflow}`** | `KITTI/data_tracking_image_2.zip` (`15.8 GB`), `nuscenes_concise.tar.gz` (`56.7 GB`), `tapvid_davis.pkl` (`2.48 GB`), `waymo-sceneflow` | Outdoor driving / tracking archives | `waymo-sceneflow` **BLOCKED** (`EvalCorpus:waymo`); `tapvid_davis` skipped (tracking eval benchmark); `KITTI`/`nuScenes` kept in reserve for `shard01+` | Deferred to future shards |
| **Open HuggingFace (direct Orchard pull, 0 Trinity IO)** | `geyongtao/dynamic_replica` (`train_001..020.zip`, `~19 GB` ea), `aharley/pointodyssey` (`sample.tar.gz` `3.3 GB`, `train.tar.gz.part*`), `yinloonga/HOI4D` (`23.3 GB`), `jesbu1/bridge_v2_lerobot`, `nvidia/ffs_stereo4d` | Ungated public dynamic 4D & real-world manipulation corpora | Clean public train splits (`0` eval overlap, `0` LIBERO MuJoCo overlap) | Ready for `shard01+` directly on Orchard `/tmp` |

---

## 2. Audited Train-Only Manifest (`shard00`: 100 Real-World Dynamic Clips)

- **Manifest:** `/scratch/jjyeung/orch_home_distill/work_dyn4d_train/clean_dyn4d_train_manifest.jsonl` (mirrored to `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_inputs_v1/clean_dyn4d_train_manifest.jsonl`)
- **Staged Input Archive:** `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_inputs_v1/shard00_inputs.tar` (`640,696,320` bytes / `640.70 MB`, `sha256: fd68287de1862445c65dc58336543adc4c7687682542b2c79e66db18094e4d8e`)
- **Trinity IO Budget Compliance:** Total `/data3` read = **`845.23 MB`** @ **`2.22 MB/s`** average (`<= 6 MB/s` cap); GCS upload streamed via persistent Orchard SSH ControlMaster at **`5.7 MiB/s`** (`0 B` `/home` NFS `gcloud` IO, `0 B` `/project/community` data footprint).

| Source Dataset | Clips | Unique Scenes / Parent Videos | Resolution (`saved_hw`) | Temporal Window (`32` frames) | Median Inter-Half L1 Motion |
|---|---:|---:|---|---|---:|
| **`ego4d_v1_train`** | `50` | `50` distinct `parent_video_uid`s (cleaning `13`, crafting `5`, cooking `4`, mechanic `6`, construction `3`, music `3`, pets `2`, gardening `2`, hygiene `2`, etc.) | `388×518` / `291×518` PNG | `~8.0 s` continuous window (`~3.88 Hz` med) | `45.00` (`min 9.80`, `max 79.91`) |
| **`argoverse2_sensor_train`** | `50` | `50` distinct `train/` logs (`stereo_front_left`) | `392×518` PNG (4:3 landscape) | `7.75 s` continuous (`stride 5`, `4.00 Hz`) | `30.13` (`min 9.65`, `max 61.61`) |
| **Total `shard00`** | **`100`** | **`100`** | Native Point4D aspect fit | `32` dense frames/clip (`3,200` frames) | Active real-world 4D motion |

### Zero-Leak & Canary Verification Receipts
Independent audit (`work_dyn4d_train/audit_manifest_and_canaries.py` → `work_dyn4d_train/independent_audit_receipt.json`):
- **`split_guard_sha256`:** `65db3db30563514b3ff4f9325a2d9757a8f1d989b51bd69410981b2c7c990ad0`
- **`blocked_hits`:** **`0 / 100`** across all `clip_id`, `video_id`, and `scene_id`/`parent_video_uid` variants in `Dynamic4DExclusionGuard`
- **`vq3d_overlap`:** **`0 / 100`** against all `44` unique VQ3D registered clip UIDs (`trinity-0-8:/scratch/jjyeung/vq3d_poses/reg_clips/`)
- **`av2_valtest_overlap`:** **`0 / 100`** against all `300` Argoverse-2 `val` (`150`) + `test` (`150`) logs
- **Positive Canaries (ALL BLOCKED `100%`):**
  - `Dynamic4DExclusionGuard.verify_all_benchmarks_blocked()`: `BENCH_v2`, `K1-heldout`, `R0`, `dev-S1`, `withheld-80`, `VSTI-450` (`50/50`), `ReSTI/STI ScanNet` (`150/150`), `Ego-Exo4D` (`41/41`), `HD-EPIC` (`128/128` recordings & `12/12` subject IDs)
  - Explicit corpus/pattern positive canaries: `ReSTI-Waymo`, `ReSTI-Omni6DPose`, `OSI-0002`, `DSI__hflip`, `EGO4D fho_hands_val`, `EGO4D vq_val`, `Argoverse-2 val/test`
- **Negative Canaries (ALL PASSED `0` hits):** `ego4d_1c4caad1-19d2-450f-89e5-d894f45dc1e4`, `ego4d_c57728b8-84f4-49cf-ab06-6f8eb70a4f93`, `ego4d_f642836a-c51c-4fec-93d2-5aa07c2bf35b`

---

## 3. Orchard `1× H100 general` Extraction Job (`176708`) — Live Verification

- **Slurm Job:** `176708` (`a15_cot_ap4d01`, `--partition=general --qos=general_qos --gres=gpu:1 --cpus-per-task=16 --mem=128G --time=03:00:00`)
- **Advanced Jobs Untouched:** `176693` (`RUNNING`, `advanced`, `4× H100`) and `176694` (`PENDING`, `advanced`, `4× H100`) were never modified or disrupted.
- **Orchard `/tmp` Staging & GCS Output:** Weights (`point4d_final.pt` `SHA256` checked + `mapanything/model.safetensors` `SHA256` checked), caches, inputs (`shard00_inputs.tar` `SHA256` checked), and active `.npz` stores live strictly on compute-node `/tmp` (`≥250 GiB` gate); final validated archive streams to:
  `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard00/shard00_point4d_32f.tar.zst`

*(Updating live per-clip validation telemetry below once first clips complete...)*
