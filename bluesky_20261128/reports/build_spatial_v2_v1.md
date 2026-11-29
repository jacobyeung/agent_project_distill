# Spatial-V2 v1.0 Build, Phase 1A Codex Closure & Real-Weights 10.8B GPU-7 Verification Report

- **Date:** 2026-11-28
- **Host / GPU:** `trinity-2-28`, GPU `7` ONLY (`NVIDIA RTX 6000 Ada Generation`, 48 GB)
- **Code Scope:** `/scratch/jjyeung/orch_home_distill/spatial_v2/` (untouched excluded files: `train_stage1b_geom.py`, `eval_stage1b_geom.py`, `stage1a_arm_c.py`, `train_arm_c.py`)
- **Pytest Suite:** **`59 / 59 PASSED`** (`0 failed, 0 skipped`, `61.06s` on CPU)
- **Real 10.828B GPU-7 Receipt:** [`g0_v4_spatial_v2_v1_gpu7_receipt.json`](/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v4_spatial_v2_v1_gpu7_receipt.json) (**`PASS`**, exact `0.0` bitwise offline cold-reload parity across all 6 outputs!)

---

## 1. Phase 1A — Closure of All 7 Residual Findings from `audit_g0_v3_codex.md`

Every residual finding in `audit_g0_v3_codex.md` is closed and regression-tested in `spatial_v2/tests/test_g0_admission.py::test_g0_v4_codex_7_residual_items_closure` (including all 4 adversarial Codex reproductions):

| # | Residual Finding (`audit_g0_v3_codex.md`) | Root Fix Implemented | Verified Code & Test Evidence |
|---|---|---|---|
| 1 | Fail-closed E05 v2 join (`stage2_data.py:455,684`) | Added canonical K1 exclusion-dir SHA256 (`0285de23...305b8`) -> expected E05 `exclusion_sha256` (`a86f177c...111b`) validation; removed `row_scene` from `row_room_keys` so exact `canonical_room` match is required; fail-closed validation on `crop_k_hash`, finite/matching `timestamps`, and both `frame_ids` and `contact_frames_1idx`. | `spatial_v2/stage2_data.py` (`Stage2RoomExclusionGuard`, `verify_e05_v2_capture_join`); rejects `"0"*64`, `"scannet/scene9999"`, and `frame_ids=[0], contact_frames_1idx=[99]`; matches `5,476/5,476` real `e05_v2_all_verified.jsonl` rows (`0` rejected). |
| 2 | Original `frame_ids` reach Qwen3.5 | Added `format_frame_index_prompt` prepending `Frame indices (1-indexed): [...]` on E05 v2 prompts; wired `frame_ids` through `train_stage2.py` -> `SpatialV2Stage2Model.forward`/`forward_unified` onto Qwen3.5 MRoPE temporal axis `mrope_position_ids[0]` (`frame_ids=None` retains exact `0.0` legacy parent parity). | `spatial_v2/stage2_data.py`, `spatial_v2/stage2_model.py`, `spatial_v2/train_stage2.py`; verified prompt marker & MRoPE shift on real GPU-7 batch. |
| 3 | Orchard manifest GT path rebasing | Added `resolve_manifest_gt_path(raw_gt_path, gt_root, search_roots)` + `gt_root` propagation across `build_clean_k1_splits`, `LocalK1CaptureDataset`, `Stage2SpatialDataset`, `eval_k1_arm_c_parity`, `eval_k1_native_bundle`, `--gt-root` CLI flags, and `GT_ROOT` forwarding in `orchard_stage2_launch.sh`. | `spatial_v2/data_k1_local.py`, `spatial_v2/stage2_data.py`, `spatial_v2/train_stage2.py`, `spatial_v2/fast_eval.py`, `spatial_v2/orchard_stage2_launch.sh`. |
| 4 | Donor-enabled bundle cold reload | Added `scale_donor_enabled` to `SpatialV2Stage2Model.__init__`, wired `scale_donor_enabled=bool(cfg.get("scale_donor_loaded", False))` in both `load_unified_bundle` and `cold_load_consolidated_bundle`, preserving FP32 `log_gamma_donor` and sharding `scale_donor` in `fp32_mp` under FSDP2. | `spatial_v2/stage2_model.py`, `spatial_v2/train_stage2.py`. |
| 5 | `P0.5` boundary-free `eval()` guard | `_resolve_prompt_only_mask` fails closed (`ValueError`) in BOTH `train()` and `eval()` whenever both `labels` and `prompt_attention_mask` are `None` unless `allow_full_prompt_slots=True` is passed explicitly (`forward_unified` passes `allow_full_prompt_slots=True` as the prompt-only deployment entrypoint). | `spatial_v2/stage2_model.py`; all 59 pytest tests enforce explicit boundaries. |
| 6 | Train vs deploy resize parity | Added `antialias=True` to bilinear `F.interpolate` in `SpatialV2Stage2Model.forward_unified` and `fast_eval._norm_rgb_imagenet` (matches PIL `BILINEAR` on `128x128 -> 112x112` checkerboard to `< 0.01` max abs diff). | `spatial_v2/stage2_model.py`, `spatial_v2/fast_eval.py`. |
| 7 | Per-subsystem trained provenance, per-capture parity & GaugeTwin paired return | Added `trained_subsystems: {"lm", "geometry", "slots", "vla"}` checksum delta tracking (`snapshot_subsystem_checksums`, `record_trained_subsystems_delta`); `fast_eval` requires `trained_subsystems["geometry"]` for `heads_trained=True` (rejecting LM-only updates) and verifies per-capture parity bounds via `per_clip`; added `return_gauge_twin_pair` on `Stage2SpatialDataset` + paired collation. | `spatial_v2/stage2_model.py`, `spatial_v2/train_stage2.py`, `spatial_v2/fast_eval.py`, `spatial_v2/stage2_data.py`. |

---

## 2. Phase 1B — Modular `Spatial-V2 v1.0` Architecture & Module Map

Built inside `/scratch/jjyeung/orch_home_distill/spatial_v2/` per `bs4_spatial_v2_v1_codex.md` (Part 1 & Part 2) and `result_qmg_se3_bridge.md` (Section 7). **All v1.0 options are constructor-controlled with legacy defaults (`False` / `"legacy"` / `"reference"`), guaranteeing `0` extra parameters, `0` LoRA wrappers, `0` hooks, and exact `0.0` forward/state-dict identity for legacy callers.**

| Module | Role & Verified Invariants |
|---|---|
| `spatial_v2/config.py` | Added `MicroGrounderConfig`, `VisionLoRAConfig`, `ArmCV1Config`, `FastDeltaNetConfig`, `NavV1Config`, `ServingConfig`, extended `GeoControlSlotsConfig` (`implementation="legacy" \| "structured_se3"`), and registered `"spatial_v2_v1"` & `"spatial_v2_v1_tiny"` in `MODEL_REGISTRY`. |
| `spatial_v2/qwen_vision_features.py` | Single-pass `extract_qwen_vision_features` (0 hooks when `capture_taps=False`; temporary hook on `blocks[mid]` removed in `finally:` when `capture_taps=True`, raster-unblocked `x17` and `x26norm = merger.norm(last_hidden_state)`, exact `0.0` diff on `vis_base`) + in-place `QwenVisionLoRALinear` (`B=0` exact step-0 identity, uniform dtype for FSDP2) installed on `blocks[25:27]` + `merger` BEFORE FSDP2. |
| `spatial_v2/micro_grounder.py` | Production multi-view `QwenMicroGrounder` (`8.65M` params at full 9B width): `HighResRGBStem`, `BidirectionalVLBlock` (all-False mask NaN guard), CenterNet + FCOS + Stage-2 RoI refiner + `28x28` eroded masklet decoder + calibrated presence head + view-chunk gradient checkpointing + 1D FSDP2-safe `sim_logit_scale`; zero labels/teacher files. |
| `spatial_v2/arm_c_loader.py` & `spatial_v2/causal_arm_c.py` | Exposes `rel_depth_full` (`280x280`, zero extra FLOPs), `rel_conf_full`, and `next_kv_cache` on `ArmCTrunkOutput`; adds timestamp block-causal attention (`t_j <= t_i`, letting simultaneous cameras attend bidirectionally while strictly blocking future timestamps with exact `0.0` drift) and FSDP2-safe `arm_c_kv_cache_context` executing inside `blk.__call__`. |
| `spatial_v2/stream_state.py` | Typed functional streaming runtime state: `ObservationKey(episode_id, camera_id, frame_id)`, bounded FIFO `ArmCKVCache`, FP32 `StructuredEntityState` (`pos_3d`, `vel_3d`, `cov_3x3`, `cov_spatial_3x3`, `advance_dynamic(dt)`), and `StreamState` deduplication. |
| `spatial_v2/native_depth.py` | Exposes `z_hi` (`280x280` DualDPT-guided native metric depth, `da3_metric_exported=False`) and `z_hi_conf` directly from `NativePoseScaleGravityHead._forward_fp32`. |
| `spatial_v2/native_slots.py` | Preserves legacy `GeoControlSlots` untouched; integrates verified SE(3) algebra, `DifferentiableMasklet3DLifter` (signed `fx < 0` mirror parity, asymmetric Cauchy IRLS), `SE3PrecisionBeliefFuser` (FP64-internal centered fusion, `topk_mahal` + world Cauchy IRLS), `QMGToSE3SlotBridge`, and `StructuredSE3ControlSlots` (`1` camera + `5` QMG query-conditioned + `26` ordinary slots, strict FP32 storage, `< 1e-5` SE(3) equivariance/invariance). |
| `spatial_v2/fast_deltanet.py` | Clean GatedDeltaNet chunk solver dispatcher: `"reference"` (HF default), `"solve_triangular"` (exact PyTorch autograd, safe for training + serving), and `"triton_fwdsub"` (inference-only 64×64 Triton kernel that explicitly raises `RuntimeError` if called under autograd with `requires_grad=True`). |
| `spatial_v2/nav_head.py` | `FactorizedNavActionHead` (`p(STOP) = sigmoid(s)`, `p(a != STOP) = (1 - sigmoid(s)) * softmax(m)_a`) with differentiable polar free-space grid from native `pmap_cam` + SE(3) slot conditioning + polar subgoal conditioning. |
| `spatial_v2/stage2_model.py` & `spatial_v2/train_stage2.py` | Wires single-pass shared ViT, multi-resolution `vis_delta` interpolation (`10x10` Arm C -> `12x12`/`20x20`/`24x24` Qwen without compressing `vis_base`), exact **L8 grounding boundary** (strictly `P0.5`-masked `L0+L8` -> `QwenMicroGrounder` -> `StructuredSE3ControlSlots`), `L16/L24` gated slot cross-attention, optional serving `action_exit_layer=24`, FSDP2 sharding (`micro_grounder` + `scale_donor` + `StructuredSE3ControlSlots`), and complete offline bundle serialization/cold-reload. |

---

## 3. Pytest Verification Summary (`59 / 59 PASSED`)

Command:
```bash
OMP_NUM_THREADS=4 PYTHONPATH=/scratch/jjyeung/orch_home_distill \
  /scratch/jjyeung/envs/p1cpu/bin/python -m pytest -v /scratch/jjyeung/orch_home_distill/spatial_v2/tests/
```

| Test File | Passed / Total | Key Coverage |
|---|---|---|
| `test_dynamic_4d.py` | `4 / 4` | 4D stationarity, composite 4D backward, zero-leak guards |
| `test_g0_admission.py` | `28 / 28` | All P0.1–P0.8, P1.1–P1.10, 2-rank FSDP2 G0-v3, real E05 v2 exact join, **Phase 1A 7/7 Codex closure** |
| `test_spatial_v2.py` | `9 / 9` | Core Spatial-V2 geometry, SE(3), TTBA, FlowExpert, 11 Codex regressions |
| `test_spatial_v2_v1.py` | `10 / 10` | Legacy zero-overhead identity; single-pass ViT tap + `B=0` LoRA identity; `L8` `P0.5` `0.0` gold-answer/pad leakage; pure `action_loss` full gradient flow through all 12 subsystems; `<1e-5` SE(3) equivariance/invariance + signed `fx<0` mirror; timestamp block-causal Arm C + KV cache + `StreamState`; multi-res geometry bridge + exact `0.0` `L24` exit; `solve_triangular` fwd/bwd parity + `triton_fwdsub` autograd fail-closed guard; `FactorizedNavActionHead` normalization & spatial grads; **2-rank Gloo FSDP2 full v1.0 + asymmetric `view_mask` + offline cold-reload** |
| `test_stage1a.py` | `4 / 4` | Room exclusion canaries, local K1 dataset, Stage-1A isolation & metrics |
| `test_stage2.py` | `4 / 4` | Zero-init identity, grad-checkpoint equivalence, masked NaN edge cases |
| **Total** | **`59 / 59`** | **`0 failed, 0 skipped` (`61.06s`)** |

---

## 4. Real-Weights 10.828B GPU-7 FSDP2 + Isolated Offline Cold-Reload Receipt

Executed strictly on GPU `7` (`NVIDIA RTX 6000 Ada Generation`, 48 GB) via two clean sequential OS processes (so the isolated cold-reload + latency verifier starts with `2 MiB / 49140 MiB` free VRAM):
- **Weights loaded:** `m544_full_weights` (`Qwen3.5-9B`, 32L) + `DA3-Nested` (40 blocks) + `stage1b_geom_v1/v3/ckpt_best.pt` (`143` delta/native head keys) + `QwenMicroGrounder` (`8.65M`) + `VisionLoRA` (blocks 25..26 + merger) + `StructuredSE3ControlSlots` + `QwenOFT` = **`10,827,674,216` params (`10.828B`)**, `da3_metric_exported=false`.
- **Real E05 v2 batch (`e05_v2_all_verified.jsonl`):** `5,476 / 5,476` matched (`213` train captures, `0` rejected, `20` geometry-only), sample `arkitscenes/41069076` (`has_lm_target=true`, `9` supervised label tokens, all 6 `contact_frames_0idx=[0,5,10,19,20,23]` present in `sampled_frame_ids=[0,1,5,10,19,20,23,31]`, `Frame indices (1-indexed):` present, `0` tool telemetry leaks).
- **Real FSDP2 (`nccl`) + BF16 compute + FP32 master step:**
  - `222` BF16 groups + `53` FP32 groups; `conv1d_is_separate_fsdp_child=false` (`is_dtensor_in_forward=false`, `torch.float32`); `72/72` hooked FP32 `GatedDeltaNet` params.
  - Step time `4.604s`, peak VRAM **`28.704 GiB`**, `loss = 8.6114` (`l_lm = 3.2429`, `l_geo = 4.5819`, `l_vla_aux = 1.5734`), `0` NaN/Inf.
  - Strictly nonzero finite gradients & AdamW updates (`lm_lr=1e-5`, `frontend_lr=5e-5`, `head_lr=2e-4`) across **every** subsystem:
    - `vision_lora` (`max_grad = 0.2480`, `blk26_b delta = 1.00e-5`)
    - `QwenMicroGrounder` (`max_grad = 0.00726`, `hm_head delta = 1.99e-4`)
    - `StructuredSE3ControlSlots` / `QMGToSE3SlotBridge` (`max_grad = 6.0719`, `slot_enc delta = 5.00e-5`)
    - `Arm C` trunk (`max_grad = 3.9825`, `delta = 5.01e-5`) + `depth_head` (`max_grad = 0.4083`, `delta = 5.00e-5`)
    - `Qwen3.5` layer 30 (`max_grad = 5.5938`; `mlp.down_proj delta = 1.00e-5`, `A_log delta = 1.00e-5`, `conv1d delta = 1.01e-5`)
    - `QwenOFT` (`max_grad = 2.8594`, `action_mean_head delta = 2.44e-4`)
  - `trained_subsystems = {"lm": true, "geometry": true, "slots": true, "vla": true}`.
- **Isolated fresh-subprocess offline cold reload (`HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, SHA256 verified):**
  - `trinity_path_free = true`, `verified_fp32_count = 72`, `rotary_dtypes = fp32` (`inv_freq` & `original_inv_freq`), `structured_se3_slots_fp32_verified = true`, `1.0001` layer-0 FP32 sentinel preserved verbatim inside hooked forward (`1.000100016593933`).
  - **Exact `0.0` bitwise parity** across all 6 outputs (`logits`, `z_final`, `z_hi`, `qmg_presence`, `slots_center_3d`, `actions_mean` = `0.0` max abs diff!).
  - `fast_eval` `eval_habitat_e0_fov` on the exported bundle confirmed `heads_trained = true`, `optimizer_steps = 1`, `da3_metric_exported = false`.

---

## 5. Honest Integrated Batch-1 VLA Latency Profile (Real 10.828B Weights, RTX 6000 Ada GPU 7)

All timings measure the **complete integrated `Spatial-V2 v1.0` forward path end-to-end** (`shared Qwen ViT + vision LoRA + x17/x26norm taps + Arm C 280px + Stage-1B native z_hi + Qwen L1..L8 + QwenMicroGrounder + StructuredSE3ControlSlots/QMGToSE3SlotBridge + Qwen L9..L24/L32 + gated slot cross-attention L16/L24 + QwenOFT`, `prompt_tokens=32`, `B=1`, `100` warmup + `200` CUDA-Event timed iterations; `25+50` for HF `reference` baseline):

### End-to-End Integrated Latency Table

| Config (Qwen px / Arm C `280px`) | Depth | `reference` (HF default) p50 | `solve_triangular` p50 / p95 | `triton_fwdsub` p50 / p95 | Peak VRAM | `<= 140 ms` Target |
|---|---|---:|---:|---:|---:|---|
| **Nav `N=1`, `320px`** | `tap-24` | — | — | **121.69 ms** / 125.57 ms | 20.50 GiB | **PASS** |
| **Nav `N=1`, `320px`** | `32L` | — | — | 151.43 ms / 161.02 ms | 20.50 GiB | — |
| **LIBERO `N=2`, `320px`** | `tap-24` | — | — | **134.02 ms** / 134.63 ms | 20.65 GiB | **PASS** |
| **LIBERO `N=2`, `320px`** | `32L` | — | — | 159.19 ms / 159.91 ms | 20.65 GiB | — |
| **Nav `N=1`, `384px`** | `tap-24` | — | **120.19 ms** / 120.69 ms | **121.32 ms** / 127.62 ms | 20.50 GiB | **PASS** |
| **Nav `N=1`, `384px`** | `32L` | — | 146.15 ms / 147.12 ms | 149.15 ms / 155.30 ms | 20.50 GiB | — |
| **LIBERO `N=2`, `384px`** | `tap-24` | 195.52 ms | **139.93 ms** / 140.55 ms | **139.95 ms** / 140.41 ms | 20.65 GiB | **PASS** (`-55.6 ms` / `1.40x` vs HF ref!) |
| **LIBERO `N=2`, `384px`** | `32L` | — | 165.50 ms / 166.00 ms | 166.62 ms / 173.29 ms | 20.65 GiB | — |
| **Nav `N=1`, `640px`** | `tap-24` | — | — | 146.47 ms / 148.67 ms | 20.51 GiB | `+6.5 ms` above 140 ms (eager) |
| **Nav `N=1`, `640px`** | `32L` | — | — | 170.87 ms / 179.96 ms | 20.51 GiB | — |
| **LIBERO `N=2`, `640px`** | `tap-24` | 254.88 ms | 223.57 ms / 224.56 ms | **222.70 ms** / 225.53 ms | 20.84 GiB | `+82.7 ms` above 140 ms (`-32.2 ms` vs HF ref) |
| **LIBERO `N=2`, `640px`** | `32L` | — | 265.90 ms / 272.35 ms | 264.37 ms / 266.46 ms | 20.84 GiB | — |

### Per-Stage Breakdown (`triton_fwdsub`, RTX 6000 Ada GPU 7, p50 ms)

| Stage | Nav `N=1` `384px` | LIBERO `N=2` `384px` | LIBERO `N=2` `640px` |
|---|---:|---:|---:|
| Shared Qwen ViT (`+ tail LoRA + x17/x26norm`) | 14.58 ms | 17.84 ms | 40.68 ms |
| Arm C (`280px`, 40 blocks) + Stage-1B native `z_hi` | 44.55 ms | 52.74 ms | 52.34 ms |
| Qwen3.5 `L1..L8` | 11.79 ms | 15.88 ms | 35.67 ms |
| `QwenMicroGrounder` (`L8`) | 7.96 ms | 8.17 ms | 9.19 ms |
| `StructuredSE3ControlSlots` / `QMGToSE3SlotBridge` | 13.79 ms | 15.22 ms | 15.24 ms |
| Qwen3.5 `L9..L24` | 23.54 ms | 31.67 ms | 72.07 ms |
| Qwen3.5 `L25..L32` *(skipped in `tap-24`)* | *(11.74 ms)* | *(15.85 ms)* | *(35.98 ms)* |
| `QwenOFT` action readout | 0.96 ms | 0.95 ms | 0.96 ms |
| **Sum (`tap-24` / `32L`)** | **117.16 / 128.90 ms** | **142.47 / 158.33 ms** | **226.15 / 262.12 ms** |

### Honest Serving Takeaways & CUDA Graph Probe Finding
1. **The `<= 140 ms` target is ALREADY MET in pure eager BF16** (zero CUDA graphs!) at `tap-24` for **`Nav N=1 320px` (`121.7 ms`)**, **`Nav N=1 384px` (`120.2 ms`)**, **`LIBERO N=2 320px` (`134.0 ms`)**, and **`LIBERO N=2 384px` (`139.93 ms`)**, with **`55.6 ms` (`1.40x`) speedup** over HuggingFace's default GatedDeltaNet loop (`195.52 ms -> 139.93 ms`).
2. **`solve_triangular` and `triton_fwdsub` tie at `N=1..2` (`139.93` vs `139.95 ms`)** because both eliminate HF's 64-step Python loop into a single GPU launch per chunk (`N_chunks = 5..13`); `solve_triangular` is also exact-autograd training-safe!
3. **Why `640px LIBERO N=2` is `222.7 ms` (`tap-24`):** Qwen visual tokens grow `2.78x` (`288 -> 800`), adding `+22.8 ms` in Qwen ViT and `+60.2 ms` in Qwen `L1..L24`, while Arm C (`52.3 ms`), `QwenMicroGrounder` (`9.2 ms`), and `StructuredSE3ControlSlots` (`15.2 ms`) stay essentially constant!
4. **Honest `CUDAGraph` probe:** Full-model `torch.cuda.CUDAGraph` capture failed with `cudaErrorStreamCaptureInvalidated` because host-sync guards (`vm_bool.all().item()`, dynamic `torch.tensor([[1, h2, w2]], device=...)` in `extract_qwen_vision_features`, and `.item()` checks in `native_slots.py`) execute during eager forward. Removing those host-sync `.item()` branches in a static-shape serving mode (plus caching `grid_thw` on GPU and compiling/graphing `Arm C` `52.7 ms` + `Qwen L1..L24` `47.5 ms`) is the clean next lever to drop `384px LIBERO N=2` well below `110 ms` and bring `640px Nav N=1` (`146.5 ms`) below `125 ms`.
