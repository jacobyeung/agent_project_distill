# Clean Train-Only Dynamic 4D Video Inventory, Zero-Leak Manifest & Orchard `Point4D` Shard-00 Launch

**Date:** `2026-11-28` | **Lane:** `bluesky28/discover_dyn4d_train` | **Coordination Host:** `trinity-2-28` (CPU only, 0 Trinity GPUs touched) | **Extraction Compute:** Orchard `general` (`1× H100`, Slurm Job `176715`, `a15_cot_ap4d06`, `orchard-community-4`)

---

## 1. Bounded Inventory of Dynamic Video Assets (GCS, Orchard, Trinity `/data3/shared`, Open HuggingFace)

All discovery checks ran bounded single-level listings (`0` broad NFS scans, `0` deletions, `0` edits to `spatial_v2/`, `0` writes to `/data2` or `/home`, `0` Trinity GPUs used).

| Source / Location | Exact Path / URI | Volume & Format | Eval-Leak / Domain Verdict | Action Taken |
|---|---|---|---|---|
| **GCS `gs://cmu-gpucloud-jjyeung/ae/`** | `b2__...point4d_final.pt` (`5.80 GB`), `b5__...any4d_4v_combined.pth` (`7.73 GB`), `b5__...moge_vitl_model.pt` (`1.26 GB`), `b3__...dense96_inputs_v1.tar` (`0.84 GB`) | 4D teacher weights + `OSI`/`STI` eval fixture inputs | Weights clean (`point4d_final.pt` SHA256 `dacdabdd8678da9f247f6ac51aefcd1771a94af4b677166a5683b6971c4950cb`); `dense96_inputs_v1.tar` is **BLOCKED eval** (`OSI`/`STI`) | Verified weight SHA256s; blocked eval inputs |
| **GCS `orchard_data_20261103/`, `orchard_next/`, `aws_return/`** | `orchard_next/frames/{S1..S4A}`, `orchard_data/renders_*`, `aws_return/p/*.tar` | Static indoor rooms (ScanNet/ARKit/ProcTHOR/Hypersim) | Static scenes only (no moving 3D objects) | Excluded from dynamic 4D mix |
| **Orchard `/project/community/jjyeung/newbench_dyn4d/`** | `weights/{point4d,mapanything}`, `code_v2/`, `upstream/{Point4D,producer}`, `sources/{dinov2,map-anything}`, `pydeps/` | Pinned `Point4D + MapAnything + Gravity` stack (`16.4 s/clip` on `1× H100`); `dense96_inputs_v{1,2}` are eval `OSI`/`STI` | Producer code & weights verified (`point4d_final.pt` `dacdabdd...c4950cb`, `mapanything/model.safetensors` `981f060c...ed5a3a0`); `dense96_inputs` **BLOCKED eval** | Staged weights into compute-node `/tmp` (`0 B` `/project` data write) |
| **Orchard `/project/community/jjyeung/45e92888780e/data/lerobot/`** | `libero_{goal,object,10,spatial}_no_noops_1.0.0_lerobot` | `428` Goal, `454` Object, `379` LIBERO-10, `432` Spatial (`256×256` AV1 MP4, 20 fps) | `libero_spatial` **BLOCKED** (downstream VLA eval); `Goal/Object/10` **QUARANTINED** (shared MuJoCo Franka tabletop renderer — excluded to preserve zero-domain-leak LIBERO-Spatial transfer) | Not used in Stage-2 pretraining |
| **Trinity `/data3/shared/datasets/EGO4D/v1/clips/`** | `1,723` real-world egocentric MP4 clips + `v1/annotations/` + `ego4d.json` | **`212` strict parent-video-disjoint `train`-only clips** (`1920×1440` / HD, 30 fps) after excluding all `val`/`test`/`vq_train`/`vq_val` clips & parent videos | **CLEAN TRAIN-ONLY** (`0` overlap with Ego-Exo4D, HD-EPIC, VQ3D, VSI/VSTI/ReSTI/OSI/DSI) | **SELECTED (`50` clips in `shard00`; `162` remaining for `shard01+`)** |
| **Trinity `/data3/shared/datasets/ArgoVerse2/Sensor/train/`** | `700` `train/` logs (`val=150`, `test=150`, `0` overlap); `stereo_front_left` `2048×1550` 20 Hz JPGs + SE(3)/calib | **`700` strict `train`-only** multi-agent outdoor driving logs (`319` frames/log) | **CLEAN TRAIN-ONLY** (`0` overlap with `ReSTI-Waymo` or any eval set) | **SELECTED (`50` clips in `shard00`; `650` remaining for `shard01+`)** |
| **Trinity `/data3/shared/datasets/{KITTI,nuscenes,tapvid_davis,waymo-sceneflow}`** | `KITTI/data_tracking_image_2.zip` (`15.8 GB`), `nuscenes_concise.tar.gz` (`56.7 GB`), `tapvid_davis.pkl` (`2.48 GB`), `waymo-sceneflow` | Outdoor driving / tracking archives | `waymo-sceneflow` **BLOCKED** (`EvalCorpus:waymo`); `tapvid_davis` skipped (tracking eval benchmark); `KITTI`/`nuScenes` kept in reserve | Deferred to future shards |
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
Independent audit (`/scratch/jjyeung/orch_home_distill/work_dyn4d_train/audit_manifest_and_canaries.py` → `independent_audit_receipt.json`, mirrored to `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_inputs_v1/independent_audit_receipt.json`):
- **`status`:** `AUDIT_PASS`
- **`split_guard_sha256`:** `65db3db30563514b3ff4f9325a2d9757a8f1d989b51bd69410981b2c7c990ad0`
- **`blocked_hits`:** **`0 / 100`** across all `clip_id`, `video_id`, and `scene_id`/`parent_video_uid` variants in `Dynamic4DExclusionGuard`
- **`vq3d_overlap`:** **`0 / 100`** against all `44` unique VQ3D registered clip UIDs (`trinity-0-8:/scratch/jjyeung/vq3d_poses/reg_clips/`)
- **`av2_valtest_overlap`:** **`0 / 100`** against all `300` Argoverse-2 `val` (`150`) + `test` (`150`) logs
- **Positive Canaries (ALL BLOCKED `100%`):**
  - `Dynamic4DExclusionGuard.verify_all_benchmarks_blocked()`: `BENCH_v2`, `K1-heldout`, `R0`, `dev-S1`, `withheld-80`, `VSTI-450` (`50/50`), `ReSTI/STI ScanNet` (`150/150`), `Ego-Exo4D` (`41/41`), `HD-EPIC` (`128/128` recordings & `12/12` subject IDs)
  - Explicit corpus/pattern positive canaries: `ReSTI-Waymo`, `ReSTI-Omni6DPose`, `OSI-0002`, `DSI__hflip`, `EGO4D fho_hands_val`, `EGO4D vq_val`, `Argoverse-2 val/test`
- **Negative Canaries (ALL PASSED `0` hits):** `ego4d_1c4caad1-19d2-450f-89e5-d894f45dc1e4`, `ego4d_c57728b8-84f4-49cf-ab06-6f8eb70a4f93`, `ego4d_f642836a-c51c-4fec-93d2-5aa07c2bf35b`

---

## 3. Orchard `1× H100 general` Extraction Job (`176715`) — Live Verification

- **Slurm Job:** `176715` (`a15_cot_ap4d06`, `--account=mt01 --partition=general --qos=general_qos --gres=gpu:1 --cpus-per-task=2 --mem=64G --time=03:00:00`) — **`RUNNING` on `orchard-community-4`** (`NVIDIA H100 80GB HBM3`).
- **Advanced Jobs Untouched:** `176694` (`a15_cot_ap71e4c0`, `RUNNING`, `advanced`, `4× H100` on `orchard-community-0`) and `176717` (`a15_cot_ap71e4c3`, `PENDING`, `advanced`) were never modified or disrupted.
- **Node-Local `/tmp` Staging & Integrity:**
  - `/tmp` free space verified: **`5,444 GiB`** (`>= 250 GiB` gate passed).
  - Weights staged to `/tmp` with strict SHA256 pass:
    - `point4d_final.pt`: `dacdabdd8678da9f247f6ac51aefcd1771a94af4b677166a5683b6971c4950cb` (**OK**)
    - `mapanything/model.safetensors`: `981f060c64664dff3272b5f5a823d350abe71a2f144444db4cfc325f3ed5a3a0` (**OK**)
    - `shard00_inputs.tar` pulled from GCS at `683.1 MiB/s`: `fd68287de1862445c65dc58336543adc4c7687682542b2c79e66db18094e4d8e` (**OK**)
- **Output Destination (EXIT-trap `.tar.zst` + SHA256 + summary + progress JSONL):**
  - `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard00/shard00_point4d_32f.tar.zst`
  - `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard00/SHARD_SUMMARY.json`
  - `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard00/progress_176715.jsonl`
- **Schema Parity Verified Inline (`extract_dyn4d_train_shard.py::validate_saved_store`):**
  - Every clip writes `point4d_32/<clip_id>.npz`, `point4d_32/tracks/<clip_id>.npz`, `gravity/stores/<clip_id>.npz`, and `receipts/<clip_id>.json` matching `spatial_v2/dynamic_4d_schema.py::load_point4d_store_to_sample` (`SO(3)` orthogonality/det `<= 1e-4`, finite positive depth, finite multi-horizon 3D flow across `(-1, 1, 4, 16)`, `p_dyn_gt + y_stat_gt == 1`, orthogonal gravity frame).

### Verified Live Per-Clip Validation Telemetry (`progress_176715.jsonl`, first 7/100 clips)

| # | `clip_id` | Dataset | `valid_depth_frac` | `flow_valid_frac` | `mean_p_dyn` | `ego_path_m` | `peak_gb` | `wall_s` |
|---:|---|---|---:|---:|---:|---:|---:|---:|
| 1 | `ego4d_f642836a-c51c-4fec-93d2-5aa07c2bf35b` | `ego4d_v1_train` | `1.0000` | `0.8281` | `0.4019` | `0.8660` | `18.664` | `22.37` |
| 2 | `ego4d_c57728b8-84f4-49cf-ab06-6f8eb70a4f93` | `ego4d_v1_train` | `1.0000` | `0.8281` | `0.6279` | `1.1276` | `18.665` | `17.45` |
| 3 | `ego4d_1c4caad1-19d2-450f-89e5-d894f45dc1e4` | `ego4d_v1_train` | `1.0000` | `0.8281` | `1.0000` | `17.0131` | `18.665` | `16.45` |
| 4 | `ego4d_fb8968f8-f72e-48b7-86f0-bf12306ca8e9` | `ego4d_v1_train` | `1.0000` | `0.8281` | `0.3283` | `1.2917` | `18.665` | `16.36` |
| 5 | `ego4d_982edbf9-2ed2-401d-8b55-d5308dc9e2f6` | `ego4d_v1_train` | `1.0000` | `0.8281` | `0.9864` | `1.2095` | `18.665` | `16.39` |
| 6 | `ego4d_bbdbfff8-3046-42f3-9ae5-c53b46fa94b5` | `ego4d_v1_train` | `1.0000` | `0.8281` | `0.4905` | `0.4634` | `18.665` | `16.40` |
| 7 | `ego4d_ce68d7bd-202c-437f-ba43-9d51a6f93f23` | `ego4d_v1_train` | `1.0000` | `0.8281` | `0.9813` | `8.6123` | `18.665` | `16.58` |

- **Steady-state throughput:** **`~16.4 s/clip`** (`~219 clips/GPU-hour`), **`18.67 GB` peak H100 VRAM**, **`0` errors**.
- **`flow_valid_frac = 0.8281`** equals the exact theoretical maximum for `T=32` frames across horizons `(-1, +1, +4, +16)`: `(31 + 31 + 28 + 16) / (4 × 32) = 106 / 128 = 0.828125`.
- **Projected completion:** Full `100`-clip `shard00` finishes and uploads `.tar.zst` to GCS in **`~28 min`** total wall time (vs `3:00:00` Slurm wall limit).

---

## 4. Immediate Scaling Path (`shard01+`)

1. **Zero-Trinity-IO Expansion (Direct Orchard `/tmp` Pull from HuggingFace):**
   - `geyongtao/dynamic_replica` (`train_001..020.zip`, clean multi-view dynamic indoor/outdoor scenes), `yinloonga/HOI4D` (`23.3 GB` RGB-D hand-object interaction), `aharley/pointodyssey`, and `jesbu1/bridge_v2_lerobot` (real-world WidowX manipulation, zero LIBERO MuJoCo domain overlap) can stream directly onto Orchard compute-node `/tmp` (`5.4+ TiB` free) at zero Trinity IO cost.
2. **Remaining Audited Trinity `/data3` Train Pools (Lightweight Throttled Staging):**
   - `162` additional strict parent-video-disjoint `ego4d_v1_train` clips + `650` additional `argoverse2_sensor_train` logs (`~6.8 GB` total `/data3` read at `<= 4 MB/s`), yielding **`~912` real-world dynamic 4D clips (~4.2 GPU-hours on 1× H100)** before touching `KITTI`/`nuScenes`.
3. **Reusable Artifacts:**
   - Local workspace: `/scratch/jjyeung/orch_home_distill/work_dyn4d_train/` (`build_clean_dyn4d_shard00.py`, `audit_manifest_and_canaries.py`, `extract_dyn4d_train_shard.py`, `submit_orchard_dyn4d_shard00.sh`, `clean_dyn4d_train_manifest.jsonl`, `independent_audit_receipt.json`)
   - Orchard job directory: `/project/community/jjyeung/spv2_dyn4d_s0/` (`logs/progress_176715.jsonl`, `logs/a15_cot_ap4d06_176715.{out,err}`)

---

## 5. Verified `shard00` Completion Receipt (`100/100` Clips, `0` Errors)

**Verified:** `2026-11-28T19:26:57Z` (`bluesky28/scale_dyn4d_shard01`, coordination on `trinity-2-28` CPU-only)

- **GCS Summary Receipt:** `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard00/SHARD_SUMMARY.json` (`548` B)
- **Verified Archive:** `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard00/shard00_point4d_32f.tar.zst` (`2,413,038,659` B / **`2.25 GiB`**, `sha256: 47bc7e7fa44bddc6718f7d6082151763e665b2192d2782d6158b1728087e8c5f`)
- **Progress Log:** `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard00/progress_176715.jsonl` (`29,516` B, `100` completed rows)
- **Overall Totals:** **`100 / 100` clips completed**, **`0` failed**, `mean_valid_depth_frac = 1.0000`, `mean_flow_valid_frac = 0.8281`, `mean_p_dyn = 0.6868`, `gravity_converged_count = 35`, `mean_wall_s = 16.068 s`, `total_wall_s = 1,607.47 s` (`26.8 min`).

| Dataset | Completed / Requested | `mean_valid_depth_frac` | `mean_flow_valid_frac` | `mean_p_dyn` | Median `ego_path_m` | `gravity_up` | `max_peak_gb` | `mean_wall_s` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `ego4d_v1_train` | `50 / 50` | `1.0000` | `0.8281` | `0.6501` | `1.444` | `0 / 50` | `18.665` | `16.494` |
| `argoverse2_sensor_train` | `50 / 50` | `1.0000` | `0.8281` | `0.7236` | `21.091` | `35 / 50` | `18.665` | `15.642` |
| **Total `shard00`** | **`100 / 100`** | **`1.0000`** | **`0.8281`** | **`0.6868`** | — | **`35 / 100`** | **`18.665`** | **`16.068`** |

---

## 6. Clean Non-Overlapping `shard01` (`300` Brand-New Dynamic Clips, `9,600` 4D Frames)

### Build, Disjointness & Zero-Leak Audit
- **Manifest:** `/scratch/jjyeung/orch_home_distill/work_dyn4d_train/clean_dyn4d_train_manifest_shard01.jsonl` (mirrored to `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_inputs_v1/clean_dyn4d_train_manifest_shard01.jsonl`)
- **Staged Input Archive:** `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_inputs_v1/shard01_inputs.tar` (`1,959,567,360` B / `1.82 GiB`, `sha256: 240b0bb06aa5816053b1cba117ce858a11c6ca1d5e484740f6eaca35815bc5d3`)
- **Trinity IO Compliance:** Measured `/data3` read = **`1,510.15 MB`** @ **`1.192 MB/s`** average (`<= 6 MB/s` cap); throttled GCS stream upload via `stream_throttled.py` over persistent Orchard SSH ControlMaster at **`5.5 MiB/s`** (`359 s`, `0 B` `/home` NFS `gcloud` IO, `0 B` `/project/community` data footprint, `0` deletions, `0` Git commands, `0` Trinity GPUs touched).
- **Cumulative Clean Dynamic 4D Scale (`shard00 + shard01`):** **`400` unique clips / `12,800` dense 4D frames** (`200` parent-video-disjoint `ego4d_v1_train` + `200` log-disjoint `argoverse2_sensor_train`).

| Source Dataset | New Clips (`shard01`) | Unique Scenes / Parent Videos | Resolution (`saved_hw`) | Temporal Window (`32` frames) | Median Inter-Half L1 Motion |
|---|---:|---:|---|---|---:|
| **`ego4d_v1_train`** | `150` (`0` skipped) | `150` NEW distinct `parent_video_uid`s (from `162` remaining) | `388×518` (`143`), `291×518` (`7`) | `~8.0 s` continuous (`3.88 Hz` med) | `45.15` (`min 5.66`, `max 82.98`) |
| **`argoverse2_sensor_train`** | `150` (`0` skipped) | `150` NEW distinct `train/` logs (from `650` remaining) | `392×518` (`150`) | `7.75 s` continuous (`4.00 Hz`) | `25.47` (`min 1.02`, `max 74.48`) |
| **Total `shard01`** | **`300`** | **`300`** | Native Point4D aspect fit | `32` dense frames/clip (`9,600` frames) | Active real-world 4D motion |

- **Independent Audit Receipt (`independent_audit_receipt_shard01.json`, mirrored to `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_inputs_v1/independent_audit_receipt_shard01.json`):**
  - **`status`:** `AUDIT_PASS`
  - **`split_guard_sha256`:** `7f7d069637b00243f297a9a8b0ac8e28084a82b8d00407a4de53797e1f152261`
  - **`blocked_hits`:** **`0 / 300`** across all `clip_id`, `video_id`, and `scene_id`/`parent_video_uid` variants
  - **`prior_overlap` (`shard00`):** **`0 / 300`** against all `100` `shard00` clips and `100` `shard00` parent videos/scenes
  - **`vq3d_overlap`:** **`0 / 300`** against all `44` VQ3D registered clip UIDs
  - **`av2_valtest_overlap`:** **`0 / 300`** against all `300` Argoverse-2 `val` (`150`) + `test` (`150`) logs
  - **Canaries:** `100%` positive canaries blocked (`BENCH_v2`, `K1-heldout`, `R0`, `dev-S1`, `withheld-80`, `VSTI-450` `50/50`, `ReSTI/STI ScanNet` `150/150`, `Ego-Exo4D` `41/41`, `HD-EPIC` `128/128` + `12/12`, `ReSTI-Waymo`, `ReSTI-Omni6DPose`, `OSI-0002`, `DSI__hflip`); `100%` negative canaries passed (`0` hits on `ego4d_b5e55401-...`, `ego4d_f131122e-...`, `ego4d_023c466a-...`).

### Orchard `1× H100 general` Extraction Job (`176740`) — Live Verification
- **Slurm Job:** **`176740`** (`a15_cot_ap4d11`, `--account=mt01 --partition=general --qos=general_qos --gres=gpu:1 --cpus-per-task=2 --mem=64G --time=03:00:00`) — **`RUNNING` on `orchard-community-0`** (`NVIDIA H100 80GB HBM3`, `GPU-cc1ee166-903c-0ace-1afc-d66b292ef4cd`).
- **Advanced Jobs Untouched:** `176717` (`a15_cot_ap71e4c3`, `RUNNING`, `advanced`, `4× H100`) and `176727` (`a15_cot_ap71e4c4`, `PENDING`, `advanced`, `4× H100`) remain completely untouched.
- **Node-Local `/tmp` Staging & SHA256 Verification:**
  - `/tmp` free space verified: **`5,633 GiB`** (`>= 250 GiB` gate passed).
  - `point4d_final.pt` (`dacdabdd...c4950cb`): **OK**
  - `mapanything/model.safetensors` (`981f060c...ed5a3a0`): **OK**
  - `shard01_inputs.tar` pulled from GCS at `837.6 MiB/s` (`240b0bb0...5bc5d3`): **OK**
- **Output Destination (EXIT-trap `.tar.zst` + SHA256 + summary + progress JSONL):**
  - `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard01/shard01_point4d_32f.tar.zst`
  - `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard01/SHARD_SUMMARY.json`
  - `gs://cmu-gpucloud-jjyeung/spatial_v2/dyn4d_teachers_v1/shard01/progress_176740.jsonl`

| # | `clip_id` | Dataset | `valid_depth_frac` | `flow_valid_frac` | `mean_p_dyn` | `ego_path_m` | `peak_gb` | `wall_s` |
|---:|---|---|---:|---:|---:|---:|---:|---:|
| 1 | `ego4d_b5e55401-1cd4-4ca8-b1aa-c827daec7b95` | `ego4d_v1_train` | `1.0000` | `0.8281` | `0.6629` | `0.3764` | `18.664` | `20.673` |
| 2 | `ego4d_f131122e-5cea-4084-8d21-373dd22befe4` | `ego4d_v1_train` | `1.0000` | `0.8281` | `0.9516` | `16.4726` | `18.665` | `16.952` |
| 3 | `ego4d_023c466a-2319-4655-9343-cfbe772a7782` | `ego4d_v1_train` | `1.0000` | `0.8281` | `0.2012` | `0.5306` | `18.665` | `15.854` |
| 4 | `ego4d_f2e21b8a-5d69-43d1-8103-c9e0470261b1` | `ego4d_v1_train` | `1.0000` | `0.8281` | `0.5351` | `0.8627` | `18.666` | `15.159` |
| 5 | `ego4d_27ff0076-1dcd-45bf-8806-1d2249d74b98` | `ego4d_v1_train` | `1.0000` | `0.8281` | `0.9503` | `8.3292` | `18.666` | `15.695` |

- **Live Health & ETA:** `5/300` inline-validated clips completed with **`0` errors**, steady-state **`~15.7 s/clip`** (`~229 clips/GPU-hour`), **`18.67 GB` peak H100 VRAM**, projected completion in **`~80 min`** total wall time (vs `3:00:00` Slurm wall limit).
- **Orchard Job Directory:** `/project/community/jjyeung/spv2_dyn4d_s1/` (`logs/progress_176740.jsonl`, `logs/a15_cot_ap4d11_176740.{out,err}`)

