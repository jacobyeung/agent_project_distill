# Native End-to-End R2R-CE Navigation VLA Harness (`N0` / `N1` / `Spatial-V2`)

**Status:** COMPLETE & SMOKE-VERIFIED on `trinity-2-28` GPU `5` (`vnice.sh`, `CUDA_VISIBLE_DEVICES=5`; zero NFS writes, zero deletions, zero `/scratch/jjyeung/orch_home_distill/spatial_v2/` edits).
**Workspace:** `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/`

## 1. Architecture & Zero-External-Tool Contract

The harness trains and evaluates a single self-contained, end-to-end differentiable `Qwen3.5-9B` Navigation VLA policy (`Qwen35NavPolicy` + `NavActionHead`) on `R2R-CE` (`N0` = base `Qwen3.5-9B`, `N1` = `step-544`, `V2` = `Spatial-V2` consolidated bundle) with **zero pixel-click solvers** and **zero external depth, pose, SAM, DA3, G3T, or teacher subprocesses** at fine-tuning or closed-loop rollout time.

| Component | File | Contract |
|---|---|---|
| Split manifest & leakage audit | `work_nav_e2e_vla/build_split_manifest.py` | Audits `R2R-CE` `train_10pct_s0`, `val_unseen_600_s0`, `rand100`, `test`, MP3D assets, K1 (`300` scenes), and E0.5 (`4,185` rows); writes immutable JSON + `.sha256`. |
| Causal RGB sharder & dataset | `work_nav_e2e_vla/nav_dataset.py` | Renders RGB-only (`256×256`, `hfov=90°`) Habitat trajectories into JPEG-in-NPZ shards; enforces `max(hist_idxs) == step_t` and hard `blocked_scenes` leakage guard. |
| End-to-end differentiable policy | `work_nav_e2e_vla/nav_policy.py` | Pure-PyTorch Qwen3.5 ViT patchifier (`max_abs_diff = 5.91e-8` vs `Qwen3VLProcessor`), causal decoder forward stopping at layer 24 (`h_16, h_24` taps), `NavActionHead` (`logits[4]` + optional `aux_polar[3]`), strict `fp32` guard on all `48` `GatedDeltaNet` (`linear_attn.{A_log, norm.weight}`) tensors across load/`.to()`/`.bfloat16()`/AdamW/export/cold reload. |
| Trainer + Orchard `4× H100` ZeRO-3 | `work_nav_e2e_vla/train_nav_vla.py`, `ds_z3_nav.json`, `orchard_train_nav_vla.sh` | Single-GPU `2-28` bf16 smoke + Orchard `4× H100` DeepSpeed ZeRO-3 bf16 (`sub_group_size=1e9`, `stage3_gather_16bit_weights_on_model_save=true`), `/tmp` staging (`>=250 GiB` check), opaque Slurm name `a15_cot_apnav*`, GCS bundle upload. |
| Closed-loop Habitat evaluator | `work_nav_e2e_vla/eval_nav_closed_loop.py`, `nav_policy_worker.py` | `nav_habitat024` (Py3.9 CUDA-EGL) drives isolated `sam3_capretry_native_v1` (Py3.12 Torch 2.10) over `/dev/shm` RGB memmap (`192 KiB`, overwritten in place, zero unlink) + `IPC_JSON:`. Reports `SR`, `SPL`, `OSR`, `NE`, `nDTW`, `SDTW`, collision rate, batch-1 p50/p95 step latency (ms), per-episode JSONL, and scene-clustered bootstrap 95% CIs. |
| Unit & invariant suite | `work_nav_e2e_vla/test_nav_e2e.py` | `pytest` verification of split disjointness, strict temporal causality, `action_loss`-only gradients + 48-tensor `fp32` `GatedDeltaNet`, export/cold-reload parity, and static AST zero-external-tool check. |

## 2. Immutable Split Manifest & Zero-Leakage Receipt

- **Manifest:** `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/manifests/r2rce_g4_split_manifest.json`
- **SHA256:** `f164d97d2d1fc50310c67536c82b37b6b40793cbed18095bdab603b7fc0b9dd9`

| Split / Audit Set | Episodes / Rows | Scenes | Role / Overlap vs Eval |
|---|---:|---:|---|
| `train_10pct_s0` (official GT) | `1,082` eps (`62,749` steps) | `61` | Primary `10%` training set; `0` overlap vs `val_unseen_600_s0`, `rand100`, `test` |
| `val_unseen_600_s0` | `600` eps | `11` | Primary held-out closed-loop evaluation (`0` train overlap) |
| `rand100` | `100` eps | `10` | `INTEGRATION_SMOKE_ONLY_NEVER_TUNE` (`0` train overlap) |
| `test` | — | `18` | Held-out (`0` overlap vs `train` and `val_unseen`) |
| MP3D `.glb` + `.navmesh` assets | `72/72` non-test scenes verified | `72` | `0` missing assets |
| K1 pretrain manifest (`a40fbc19.json`) | `300` entries (`arkitscenes: 162, scannet: 51, scannetpp: 87`) | `300` | `0` overlap with `R2R-CE` `val_unseen` / `test` |
| E0.5 pretrain manifests (8 JSONLs) | `4,185` rows | — | `0` overlap with `R2R-CE` `val_unseen` / `test` |

## 3. Verification & Real 9B GPU-5 Smoke Receipts

### 3.1 `pytest` Invariant Suite (`8/8 PASSED` in `5.46 s`)
- `test_split_manifest_sha256_and_zero_leakage`: PASSED (SHA256 + `0` overlap across all splits, K1, and E0.5).
- `test_dataset_blocks_eval_scene_leakage`: PASSED (`RuntimeError` raised on `zsNo4HB9uLZ`).
- `test_causal_history_index_selection`: PASSED (`0 <= i <= step_t`, strictly monotonic, ends at `step_t`).
- `test_strict_temporal_causality_future_slots_zero_leak`: PASSED (`max_abs_diff == 0.0` when future masked RGB & proprio slots are perturbed; non-zero response to valid current-frame edits).
- `test_cached_step_matches_full_forward_exactly`: PASSED (`max_abs_diff < 1e-5` between `act_step_cached` and full uncached forward across 5 steps).
- `test_action_loss_only_gradient_flow_and_48_fp32_deltanet`: PASSED (pure `action_loss` with `aux_polar_weight=0.0` drives finite non-zero gradients into `nav_head`, LM layer 24, LM layer 16, LM layer 1 DeltaNet, and Qwen3.5 visual encoder; all `48` `linear_attn.{A_log, norm.weight}` tensors stay `torch.float32` across `.bfloat16()`, `.to()`, and AdamW).
- `test_export_and_cold_reload_parity`: PASSED (caught and fixed a pre-load `fp32` promotion bug in `load_nav_policy_bundle` where PyTorch truncated saved `fp32` DeltaNet weights to `bf16` during `load_state_dict`; promoting before `load_state_dict` yields exact cold-reload parity).
- `test_zero_external_tool_static_imports_and_no_oracle_eval`: PASSED (zero forbidden tool imports, zero deletion calls, zero oracle follower calls in `eval_nav_closed_loop.py`).

### 3.2 Real 9.42B End-to-End Smoke on `trinity-2-28` GPU `5` (`vnice.sh`, `CUDA_VISIBLE_DEVICES=5`)

Local smoke used `/scratch/jjyeung/orch_home_distill/work_vla_where_cache/m544_full_weights` (`N1`, byte-identical `Qwen3.5-9B` architecture/config to `N0`, already on local `/scratch`) so zero bytes were pulled from `/data2` while `trinity-2-28`'s IO governor agent is silent. `orchard_train_nav_vla.sh` stages `N0`, `N1`, and `V2` identically into node-local `/tmp` on Orchard.

1. **Real Habitat `train_10pct_s0` smoke shard (`nav_dataset.py`):**
   - Output: `work_nav_e2e_vla/out/smoke_shards_12ep` (`12` episodes, `683` real RGB steps, `256×256`, `46.83 s`, `14.6 step/s`, `index_sha256=1338f1b8569247e096b3296cc02ad945d1d8193b5e30709fa094e71ff9c15159`).
2. **Real 9.42B 5-step training smoke + export + cold reload (`train_nav_vla.py`):**
   - Output: `work_nav_e2e_vla/out/smoke_9b_train_5step/{run_summary.json,metrics.jsonl,final_bundle,TRAIN_COMPLETE}`
   - Parameters: `9,419,535,095` total, `906,102,407` trainable (`top_taps`: visual merger + LM layers 15/16/23/24 + `NavActionHead`, gradient checkpointing enabled), **`48/48` `GatedDeltaNet` tensors strictly `fp32`**.
   - VRAM & throughput: weights `17.545 GiB`, **peak VRAM `24.296 GiB`**, **mean step time `1.896 s/step`** (`bs=1, ga=2, K=8, 256×256`), **`0` non-finite steps** (`loss`: `1.841 → 2.831 → 0.171 → 0.461 → 2.558`).
   - Consolidated offline bundle: `18,839,177,758` bytes (`17.55 GiB`), SHA256 `46094da8fdd54921b784c5abbc62ae934e3ec85113243988cc55ad9219518d6b`.
   - **Cold-reload parity:** `passed=true`, `verified_fp32_count=48`, **`logits_max_abs_diff = 0.0`**, **`polar_max_abs_diff = 0.0`**.
3. **Real 5-episode closed-loop Habitat `rand100` rollout of cold-reloaded 9.42B bundle (`eval_nav_closed_loop.py`):**
   - Output: `work_nav_e2e_vla/out/smoke_9b_eval_rand100_5ep/{eval_summary.json,episodes.jsonl,EVAL_COMPLETE}`
   - Worker cold load: `arm=N1`, `verified_fp32_count=48`, `peak_vram_gib=17.683 GiB`, `load_s=222.311 s` (CPU init + strict safetensors load + GPU move + 2-step warmup; note: `meta`-device init can cut cold load time ~5× in future runs).
   - **Real batch-1 RGB → action latency (`1,000` timed steps across `5` episodes, `3` scenes, `K=8` history frames `256×256`):**
     - **Policy p50:** **`143.100 ms`** (`~7.0 Hz`) | **Policy p95:** **`145.959 ms`**
     - **Full closed-loop step (Habitat EGL RGB render + `/dev/shm` IPC + 9B policy + Habitat step) p50:** **`144.825 ms`** | **p95:** **`147.861 ms`** (`< 1.8 ms` simulator + IPC overhead).
   - Smoke rollout metrics (expected after 5 steps on 12 episodes): `SR=0.0`, `SPL=0.0`, `OSR=0.20`, `NE=10.64 m`, `nDTW=0.094`, `SDTW=0.0`, `collision_rate=0.917` (mean ep), action distribution `{forward: 999, turn_left: 1, stop: 0, turn_right: 0}`, `152.53 s` total rollout time.

## 4. Ready-to-Launch Production Commands

### Step 1: Render Full `R2R-CE` `train_10pct_s0` Causal Shards (`1,082` eps, `62,749` steps) & Upload to GCS
```bash
# On trinity-2-28 GPU 5 (single GPU, ~12-15 min, ~1.8 GB compressed):
CUDA_VISIBLE_DEVICES=5 /data3/shared/scripts/vnice/vnice.sh \
  /scratch/jjyeung/orch_home_distill/work_vla_prechecks/run_nav_228.sh \
  /scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/nav_dataset.py \
  --out-dir /scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/shards_train_10pct_s0 \
  --split-manifest /scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/manifests/r2rce_g4_split_manifest.json \
  --split-key train_10pct_s0 --image-size 256 --jpeg-quality 90

# Archive and upload to GCS for Orchard /tmp staging:
tar --zstd -cf /scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/r2rce_train_10pct_s0.tar.zst \
  -C /scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/shards_train_10pct_s0 .
gcloud storage cp /scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/r2rce_train_10pct_s0.tar.zst \
  gs://cmu-gpucloud-jjyeung/nav_e2e_vla/datasets/r2rce_train_10pct_s0.tar.zst
```

### Step 2: Launch Matched `4× H100` DeepSpeed ZeRO-3 Training on Orchard (`N0`, `N1`, `V2`)
```bash
# N0 — Base Qwen3.5-9B (2,000 steps, global batch 64 = ~2.0 epochs over 62,749 steps):
sbatch -J a15_cot_apnav01 /path/to/work_nav_e2e_vla/orchard_train_nav_vla.sh N0 2000 17

# N1 — Step-544 (heads dropped, artifact SHA verified):
sbatch -J a15_cot_apnav02 /path/to/work_nav_e2e_vla/orchard_train_nav_vla.sh N1 2000 17

# V2 — Spatial-V2 consolidated GCS bundle (once available):
V2_GCS_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/<RUN_ID>/final_bundle \
  sbatch -J a15_cot_apnav03 /path/to/work_nav_e2e_vla/orchard_train_nav_vla.sh V2 2000 17
```

### Step 3: Closed-Loop `val_unseen_600_s0` Evaluation (Zero Click Solver, Zero External Geometry)
```bash
CUDA_VISIBLE_DEVICES=5 /data3/shared/scripts/vnice/vnice.sh \
  /scratch/jjyeung/orch_home_distill/work_vla_prechecks/run_nav_228.sh \
  /scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/eval_nav_closed_loop.py \
  --bundle-dir /scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/<RUN_ID>/final_bundle \
  --split-key val_unseen_600_s0 \
  --split-manifest /scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/manifests/r2rce_g4_split_manifest.json \
  --out-dir /scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/out/eval_<RUN_ID>_val600 \
  --max-steps 200 --image-size 256 --hfov-deg 90.0
```
