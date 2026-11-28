# G0-v2 Remediation Report (`spatial_v2/`)

**Audit addressed:** `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_g0_astra.md`  
**Status:** **ALL 8 P0 (`P0.1–P0.8`) and ALL 10 P1 (`P1.1–P1.10`) findings CLOSED.**  
**Pytest suite:** **45 / 45 PASSED** (`0` failed, `0` skipped, `30.51s`, `OMP_NUM_THREADS=4`, `/scratch/jjyeung/envs/p1cpu/bin/python -m pytest -v /scratch/jjyeung/orch_home_distill/spatial_v2/tests/`).  
**GPU-5 real-weights FSDP2/BF16 receipt:** `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v2_gpu5_fsdp2_receipt.json` — **`"status": "PASS"`** (`NVIDIA RTX 6000 Ada Generation`, GPU `5`, `torch 2.10.0+cu128`, `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`).

---

## Executive Receipt Summary (Real 9.6B Qwen3.5-9B + Real 40-Block Arm C + Real Tokenizer on GPU 5)

| Metric | Measured Value (`g0_v2_gpu5_fsdp2_receipt.json`) |
| --- | --- |
| Weights & delta | Real 32L Qwen3.5-9B (`m544_full_weights`) + real 40-block DA3 (`DEFAULT_DA3_ARCH_CONFIG`, zero YAML) + real Arm C step-1000 delta (`ckpt_step_001000.pt`, **84/84** trunk keys loaded, `da3_metric_exported=false`) |
| Real tokenizer | `m544_full_weights` HF tokenizer (`allow_surrogate_tokenizer=false`, `prompt_tokens=27`, `assistant_tokens=20`, `p07_privileged_sentinel_stripped=true`) |
| PyTorch FSDP2 sharding (`nccl`, `world_size=1`) | `bf16_groups=245`, `fp32_groups=53` (all groups uniform-dtype, `cast_forward_inputs=False` so FP32 rotary `(cos, sin)` is never downcast) |
| Protected FP32 GatedDeltaNet params | **72 / 72** verified at init, inside FSDP2+BF16 forward hooks, on export, and inside cold-reloaded BF16 forward hooks; `1.0001` sentinel preserved as `1.000100016593933` across FSDP2 forward and cold-reloaded forward |
| Protected FP32 rotary & geometry | `text_rotary_emb.inv_freq=torch.float32`, `vision_rotary_pos_emb.inv_freq=torch.float32`; `trunk.da3.cam_dec`, `trunk.da3.head`, `depth_head`, `pose_head`, `geo_slots` all strict `torch.float32` inside FSDP2+BF16 forward |
| P0.5 gold-answer leakage (`max_abs_diff`) | `slot_tokens=0.0`, `slot_tokens_per_view=0.0`, `masklet_logits=0.0`, `box_cxcywh=0.0`, `prefix_logits=0.0` |
| FSDP2+BF16 AdamW step | `loss=11.175519` (`l_lm=4.530903`, `l_geo=5.451321`, `l_vla_aux=2.38659`), `nan_or_inf_count=0`, `step_sec=2.386s`, `peak_vram_gib=27.227 GiB`; finite non-zero grads on `arm_c_trunk` (`26.905`), `depth_head` (`11.069`), `pose_head` (`4.696`), `geo_slots` (`25.150`), `slot_cross_attns` (`21.273`), `qwen_oft_log_std` (`22.161`), `qwen_layer31` (`22.689`), `deltanet_layer1_fp32` (`0.205`) |
| Consolidated export & offline cold reload | `total_tensors=2028`, `weights_sha256=4cb4aca2afe87f06...`, `tokenizer_saved=true`, `trinity_path_free=true`, zero `/scratch/` or `/home/` paths in `model_config.json`; bitwise cold-reload parity `logits_max_abs_diff=0.0`, `z_final_max_abs_diff=0.0`, `actions_mean_max_abs_diff=0.0` |
| Resumed backward on cold-reloaded bundle | `resumed_backward_loss=5.015337`, `resumed_depth_head_grad_norm=5.857998`, `0` NaN/Inf |

*Scope note on multi-rank launch:* `g0_v2_gpu5_fsdp2_receipt.json` exercises real PyTorch FSDP2 (`fully_shard`, `nccl`, `world_size=1`) and `get_model_state_dict(full_state_dict=True)` on a single RTX 6000 Ada GPU (`GPU 5`); a 4-rank distributed run requires the 4×H100 Stage-2 node.

---

## P0 Closure Matrix (`P0.1–P0.8`)

- [x] **P0.1 — Wire the checkpoint tokenizer into the real trainer.**
  - **Source fixes:**
    - `spatial_v2/train_stage2.py:591` adds `--tokenizer-path`; `:717–719` resolves `resolved_tokenizer_path` from `--tokenizer-path` or `--init-ckpt` directory; `:742–743` passes `tokenizer_path=resolved_tokenizer_path` and `allow_surrogate_tokenizer=bool(args.tiny and resolved_tokenizer_path is None)` to `Stage2SpatialDataset`; `:984–990` exports the same tokenizer (`tokenizer=train_ds.tokenizer`, `tokenizer_dir=tok_dir`) into the consolidated bundle.
    - `spatial_v2/stage2_data.py:865–875` refuses missing tokenizer unless `allow_surrogate_tokenizer=True`; `:698–711` refuses `DeterministicTraceTokenizer` when `allow_surrogate_tokenizer=False`.
  - **Regression tests:** `test_p0_1_real_tokenizer_wired_and_surrogate_refused` (`tests/test_g0_admission.py:912`), `test_strict_join_and_no_privileged_tokens` (`tests/test_g0_admission.py:546`).
  - **GPU-5 receipt fields:** `tokenizer.source`, `tokenizer.allow_surrogate_tokenizer=false`, `tokenizer.prompt_tokens=27`, `tokenizer.assistant_tokens=20`, `export_and_cold_reload.tokenizer_saved=true`.

- [x] **P0.2 — Load the winning Arm C delta into compatible modules, and fail on incomplete initialization.**
  - **Source fixes:**
    - `spatial_v2/stage2_model.py:1050–1089` (`ArmCNativeFrontend.load_arm_c_checkpoint`) detects legacy Stage-1A head incompatibilities (`vlm_bridge.*`, `depth_head.*`/`pose_head.*` key or shape mismatch including `depth_head.token_proj.weight` 384 vs 256) and defers incompatible legacy heads cleanly while strictly loading all required `da3.*` trunk delta keys.
    - `spatial_v2/arm_c_loader.py:486–507, 509–636` (`expected_required_delta_trunk_keys`, `load_arm_c_delta`) verifies the complete mode-specific required trunk key set (`blocks.36..39 + norm + cam_dec` for `last4`/`frozen`; `lora_a/lora_b + norm + cam_dec` for `lora16`), rejecting 1-tensor partial deltas.
    - `spatial_v2/stage2_model.py:976–982, 1545–1576, 1697–1703, 1876–1920` fails closed on missing explicit `arm_c_ckpt`, `stage1a_ckpt`, or `init_ckpt`; validates `output_loading_info=True` on `Qwen3_5ForConditionalGeneration.from_pretrained`; rejects partial/mismatched Qwen safetensors shards in `_load_qwen_safetensors` and `_load_qwen_visual_safetensors`; rejects 0-key loads in `load_stage1a_checkpoint`.
  - **Regression tests:** `test_p0_2_fail_closed_checkpoints_and_mode_specific_delta_keys` (`tests/test_g0_admission.py:983`, covers missing explicit checkpoints, 0-key Stage-1A load, partial Qwen safetensors shard rejection, 1-tensor partial Arm C delta rejection, and full trunk + legacy `depth_head.token_proj.weight` deferral).
  - **GPU-5 receipt fields:** `weights_sources.arm_c_delta_ckpt`, `weights_sources.arm_c_delta_loaded_keys_count=84`, `training_step.grad_norms.arm_c_trunk=26.905341`.

- [x] **P0.3 — Keep the real geometry path executable under the trainer's actual dtype policy.**
  - **Source fixes:**
    - `spatial_v2/arm_c_loader.py:338–387, 860–869` keeps `da3.cam_dec` and `da3.head` in strict FP32 storage across `.to()`, `.bfloat16()`, and `.half()`, and executes them inside `torch.amp.autocast(..., enabled=False)`.
    - `spatial_v2/native_depth.py:225–281, 464–497, 762–785` and `spatial_v2/native_slots.py:214–247, 350–379` keep `NativeMetricDepthHead`, `NativePoseScaleGravityHead`, and `GeoControlSlots` in strict FP32 storage and compute (`autocast(..., enabled=False)`), including SE(3) pose composition `delta_r @ r_base`.
    - `spatial_v2/stage2_model.py:984–1048, 1786–1874` snapshots/restores all FP32 geometry and GatedDeltaNet tensors across model-wide `.to()`/`.bfloat16()`/`.half()`.
  - **Regression tests:** `test_48_deltanet_fp32_load_forward_export_reload` (`tests/test_g0_admission.py:370`), `test_p0_3_p0_4_fp32_sentinel_restore_and_forward_hook_verification` (`tests/test_g0_admission.py:1077`).
  - **GPU-5 receipt fields:** `fp32_protection.geometry_submodules_inside_fsdp2_forward` (`trunk.da3.cam_dec`, `trunk.da3.head`, `depth_head`, `pose_head`, `geo_slots` all `["torch.float32"]`), `fp32_protection.geometry_output_dtypes_inside_fsdp2_forward`.

- [x] **P0.4 — Fix FSDP2 grouping and verify precision during forward, not just at rest.**
  - **Source fixes:**
    - `spatial_v2/stage2_model.py:228–331` (`apply_fsdp2_mixed_precision`) separates FP32-protected modules (`linear_attn.{A_log, dt_bias}`, `linear_attn.norm`, and all FP32 geometry submodules) into dedicated `MixedPrecisionPolicy(param_dtype=torch.float32, reduce_dtype=torch.float32, cast_forward_inputs=False)` groups and shards BF16 modules with `MixedPrecisionPolicy(param_dtype=torch.bfloat16, reduce_dtype=torch.float32, cast_forward_inputs=False)` (so every FSDPParamGroup has uniform original dtype AND FSDP2 pre-forward hooks never downcast FP32 vision/text rotary `(cos, sin)` embeddings, closing the `8.4375 -> 0.0` FSDP2-vs-reload logit parity bug).
    - `spatial_v2/stage2_model.py:1572, 1740–1773, 1894–1919` preserves exact FP32 source values on ingest (`_restore_fp32_from_pretrained_dir` direct shard read and pre-copy FP32 promotion in `_load_qwen_safetensors` / `load_state_dict`).
    - `spatial_v2/train_stage2.py:131–133, 551` wires `apply_fsdp2_mixed_precision` and restricts `--sharding` to `("fsdp2", "ddp", "none")` (removing unimplemented `zero3`).
  - **Regression tests:** `test_48_deltanet_fp32_load_forward_export_reload` (`tests/test_g0_admission.py:370`), `test_p0_3_p0_4_fp32_sentinel_restore_and_forward_hook_verification` (`tests/test_g0_admission.py:1077`).
  - **GPU-5 receipt fields:** `fsdp2_sharding={bf16_groups: 245, fp32_groups: 53}`, `fp32_protection.deltanet_expected_and_verified=72`, `fp32_protection.hooked_linear_attn_params_in_forward=72`, `fp32_protection.all_72_fp32_inside_fsdp2_bf16_forward=true`, `fp32_protection.sentinel_inside_fsdp2_bf16_forward` (`1.000100016593933` on all 3 layer-0 params), `fp32_protection.sentinel_inside_cold_reloaded_bf16_forward` (`1.000100016593933` on all 3).

- [x] **P0.5 — Close the gold-answer path around the causal LM mask.**
  - **Source fixes:**
    - `spatial_v2/stage2_model.py:2017–2042, 2105–2112` (`_resolve_prompt_only_mask`) builds strict prompt-only boolean mask `slot_text_mask` excluding all assistant/answer tokens (`labels != -100` and all positions at/after first assistant token) and padding (`attention_mask == 0`), and zeroes masked token embeddings before passing them to `GeoControlSlots`.
    - `spatial_v2/native_slots.py:438–465` masks out non-prompt/padding positions in `text_cross_attn` via both zeroing and `key_padding_mask=~safe_mask` (with all-False NaN guard).
    - `spatial_v2/stage2_data.py:162, 745–752, 1120–1124` emits explicit `prompt_attention_mask` on every trace and batch.
  - **Regression tests:** `test_p0_5_zero_gold_answer_leakage_into_slots` (`tests/test_g0_admission.py:1162`, verifies exact `0.0` diff on slots & prefix logits for both explicit `prompt_attention_mask` and label-inferred masking, non-vacuity when prompt changes, and exact `0.0` padding-token invariance).
  - **GPU-5 receipt fields:** `p05_zero_gold_answer_leakage` (`slot_tokens_max_abs_diff=0.0`, `slot_tokens_per_view_max_abs_diff=0.0`, `masklet_logits_max_abs_diff=0.0`, `box_cxcywh_max_abs_diff=0.0`, `prefix_logits_max_abs_diff=0.0`).

- [x] **P0.6 — Make "exact join" fail closed on absent evidence.**
  - **Source fixes:**
    - `spatial_v2/stage2_data.py:442–570` (`_extract_row_frame_ids_0idx`, `verify_exact_trace_join`) fails closed on absent `frame_ids`/`contact_frames_1idx`, converts 1-indexed `contact_frames_1idx` explicitly to 0-indexed, fails closed on missing `crop_k_hash`, fails closed on missing/mismatched `instance_id` (or instance-grounded trace without expected instance), and rejects missing or non-finite timestamps.
    - `spatial_v2/stage2_data.py:912–917, 951–961, 988–1059` tracks `join_stats` (`matched`, `rejected`, `geometry_only`, `rejection_reasons`), refuses to silently disable the LM stream when `e05_jsonl` does not exist (`FileNotFoundError`; geometry-only requires explicit `e05_jsonl=None`), and emits geometry-only placeholders on unmatched captures.
  - **Regression tests:** `test_p0_6_strict_exact_join_and_missing_e05_fail_closed` (`tests/test_g0_admission.py:1305`), `test_strict_join_and_no_privileged_tokens` (`tests/test_g0_admission.py:546`).
  - **GPU-5 receipt fields:** Verified via unit tests; GPU-5 receipt exercises the real tokenizer trace encoding path (`tokenizer.*`).

- [x] **P0.7 — Remove privileged payloads, not their field names.**
  - **Source fixes:**
    - `spatial_v2/stage2_data.py:222–410` (`_strip_privileged_structured_obj`, `_strip_embedded_privileged_braces`, `_strip_privileged_nested_kv`, `strip_privileged_text`, `_clean_text_field`) recursively removes privileged keys AND their entire nested payload values across dicts/lists, embedded JSON/dict blocks, arbitrarily nested `key={...}`/`key=[...]` inline spans, and XML blocks on BOTH prompts and assistant turns (`verify`, `think`, `answer`), and rejects unsupported field types (and structured fields when `reject_structured_text_fields=True`).
  - **Regression tests:** `test_p0_7_raw_json_sentinel_and_privileged_payload_stripping` (`tests/test_g0_admission.py:1356`, verifies exact audit repros `think={"box_1000": [101, 202, 303, 404]}` and `prompt='... {"tool_response": {"xyz": [991, 992, 993]}}'` plus nested `tool_response={...}` and sentinel values absent from decoded token IDs).
  - **GPU-5 receipt fields:** `tokenizer.p07_privileged_sentinel_stripped=true` (verified on real Qwen3.5 tokenizer decoded token IDs).

- [x] **P0.8 — Make the consolidated bundle reconstruct the trained parent.**
  - **Source fixes:**
    - `spatial_v2/stage2_model.py:2992–3038` (`export_config_dict`) serializes full `qwen_config` (with `_name_or_path` sanitized to `""` so zero training-tree paths leak) and self-contained `da3_arch_config`.
    - `spatial_v2/arm_c_loader.py:171–246, 288–293` (`DEFAULT_DA3_ARCH_CONFIG`, `build_da3_anyview_from_config`) builds real 40-block DA3 directly from config without opening any Trinity YAML file.
    - `spatial_v2/train_stage2.py:236–453` (`export_consolidated_bundle`, `cold_load_consolidated_bundle`) gathers full state dict across FSDP2, verifies zero `da3_metric` keys, saves `model_config.json` + `dtype_manifest.json` + `tokenizer/`, and cold-loads 100% offline with SHA256 verification and strict state dict + FP32 manifest parity.
  - **Regression tests:** `test_p0_8_nondefault_rope_theta_and_arch_offline_cold_reload` (`tests/test_g0_admission.py:1429`, verifies non-default `rope_theta=777777.0` and exact rotary `inv_freq` + logit reconstruction).
  - **GPU-5 receipt fields:** `offline_env={HF_HUB_OFFLINE: "1", TRANSFORMERS_OFFLINE: "1"}`, `export_and_cold_reload.total_tensors=2028`, `export_and_cold_reload.trinity_path_free=true`, `export_and_cold_reload.parity={logits_max_abs_diff: 0.0, z_final_max_abs_diff: 0.0, actions_mean_max_abs_diff: 0.0}`, `export_and_cold_reload.resumed_backward_loss=5.015337`.

---

## P1 Closure Matrix (`P1.1–P1.10`)

- [x] **P1.1 — Enforce prefix causality in every advertised streaming mode.**
  - **Source fixes:**
    - `spatial_v2/arm_c_loader.py:661–671, 699–703, 736–740, 768–779` routes `streaming_causal=True` through `_causal_global_step` for ALL trunk modes including `lora16` (only non-streaming `lora16` uses the direct unmasked backbone call).
    - `spatial_v2/native_depth.py:647–715` computes strictly prefix-causal `ScaleAnchor` statistics (cumulative valid floor support, prefix floor height, prefix valid camera endpoints, per-prefix `fk_baseline_m`/`cam_height_m`) over views `0..t` only.
    - `spatial_v2/native_slots.py:408–423` rejects overlapping causal streaming windows (`earliest_valid_ts <= prev_state.last_timestamp`) with `ValueError`.
  - **Regression tests:** `test_streaming_causality` (`tests/test_g0_admission.py:763`), `test_p1_1_streaming_causality_lora16_scale_anchor_and_state` (`tests/test_g0_admission.py:1527`, exercises `lora16`, active `fk_baseline_m` + `cam_height_m`, and carried `prev_state` chunk-1 prefix causality), `test_p1_8_rotated_robot_frame_covariance_and_overlap_guard` (`tests/test_g0_admission.py:2153`, verifies overlapping window rejection).
  - **GPU-5 receipt fields:** N/A (streaming causality verified via dedicated unit tests).

- [x] **P1.2 — Keep scale, gravity, and translation in one reported frame.**
  - **Source fixes:**
    - `spatial_v2/native_depth.py:867–887` subtracts reference-view translation (`t_rel_ref = t_rel - r_rel @ t_ref`) BEFORE multiplying by `s_cam`, keeping a stationary camera at any nonzero world origin strictly stationary under unequal streaming prefix scales.
    - `spatial_v2/native_depth.py:901–913` derives `gravity = F.normalize(rot_canon[..., 2], dim=-1)` directly from `rot_canon` so `rot_canon @ [0, 0, 1] == gravity` identically in both batch and streaming modes.
    - `spatial_v2/native_depth.py:952–998` folds BOTH `log(focal_ratio)` and `log(s_anchor)` into the final `log_depth == d_shape + mu_view + log_gamma_scene` decomposition, and reports ONE anchored canonical frame (`pose_out.rot == pose_out.rot_canon`, `pose_out.trans == pose_out.trans_canon == trans_final`) consumed by `PoseAnd4DLoss`.
  - **Regression tests:** `test_p1_2_p1_3_scale_anchor_masked_endpoints_and_unified_pose_frame` (`tests/test_g0_admission.py:1651`, tests translated nonzero world origin + unequal prefix scales, non-unit `focal_ratio`, non-unit `s_anchor`, `rot @ [0,0,1] == gravity`, `trans == trans_canon`, and exact `log_depth` decomposition in batch and streaming modes).
  - **GPU-5 receipt fields:** `training_step.loss_components.geo_front_pose=1.790614`, `training_step.loss_components.geo_front_depth=2.870993`, `export_and_cold_reload.parity.z_final_max_abs_diff=0.0`.

- [x] **P1.3 — Gate ScaleAnchor on observable evidence.**
  - **Source fixes:**
    - `spatial_v2/native_depth.py:544–603` (`_anchor_from_observable_stats`) gates FK baseline smoothly by `fk_obs = ((raw_pred_baseline - 1e-3) / 0.049).clamp(0, 1)` (exact identity `s_anchor=1.0` when `raw_pred_baseline <= 1e-3`) and multiplies sigmoid confidence by `total_support = (fk_support + ch_support).clamp(0, 1)` so vanishing floor support drives `w_conf -> 0` and `s_anchor -> 1.0`.
    - `spatial_v2/native_depth.py:671–686, 718–728` selects strictly valid (`view_mask == True`) first/last endpoints, ignoring masked trailing views.
  - **Regression tests:** `test_p1_2_p1_3_scale_anchor_masked_endpoints_and_unified_pose_frame` (`tests/test_g0_admission.py:1651`, verifies masked trailing views, zero predicted baseline with positive `fk_baseline_m` -> `s_anchor == 1.0`, and vanishing `floor_support` with `cam_height_m` -> `s_anchor -> 1.0`).
  - **GPU-5 receipt fields:** `fp32_protection.geometry_submodules_inside_fsdp2_forward.pose_head`.

- [x] **P1.4 — Correct and actually exercise gauge twins.**
  - **Source fixes:**
    - `spatial_v2/stage2_data.py:1301–1450` (`apply_gauge_twin`, `mode="intrinsics"`) anchors ONE unified crop box on the coarsest `(hm, wm)` grid scaled by exact integer factors across `rgb_qwen`, `rgb_da3`, `depth_gt`, `depth_valid`, `y_stat_gt`, `delta_p_gt`, `flow_valid`, `K_fine`, and `K_merged`.
    - `spatial_v2/stage2_data.py:1488–1497` (`mode="mirror"`) masks chiral `labels` to `-100`, sets `has_lm_target=False`, and sets `vla_valid=False` for chiral VLA targets.
    - `spatial_v2/stage2_data.py:1583–1595` (`mode="reference_change"`) invalidates `flow_valid` and zeroes `delta_p_gt` for any horizon crossing the cyclic roll seam.
    - `spatial_v2/stage2_data.py:1157–1165` actively invokes `apply_gauge_twin` inside `Stage2SpatialDataset.__getitem__` when `use_gauge_twins=True`.
  - **Regression tests:** `test_p1_4_gauge_twin_unified_crop_mirror_chiral_mask_and_flow_invalidation` (`tests/test_g0_admission.py:1772`, tests coordinate-indexed RGB/depth/`y_stat_gt`/`delta_p_gt`/`flow_valid` ray registration under `intrinsics` crop, mirror chiral masking, `reference_change` wrap invalidation, and live `Stage2SpatialDataset(use_gauge_twins=True)[0]`).
  - **GPU-5 receipt fields:** N/A (dataset-side transform verified via unit tests).

- [x] **P1.5 — Match deployment inputs to training inputs and honor validity.**
  - **Source fixes:**
    - `spatial_v2/stage2_model.py:2850–2987` (`forward_unified`) applies separate Qwen (`mean=0.5, std=0.5`) and ImageNet (`IMAGENET_MEAN/STD`) normalizations for `uint8`/`unit`/`qwen_norm`, wires `view_ids -> stream_ids`, and rescales supplied `K` when resizing.
    - `spatial_v2/arm_c_loader.py:927–997, 1209–1262` and `spatial_v2/stage2_model.py:784–805, 2116–2165` exclude invalid views (`view_mask=False`) BEFORE global attention in `ArmCPretrainedTrunk`, `TinyArmCTrunk`, and `DA3NestedBridge`, and construct `full_attention_mask` even when `attention_mask=None`.
  - **Regression tests:** `test_p1_5_padded_view_mask_invariance_end_to_end` (`tests/test_g0_admission.py:1856`), `test_p1_6_forward_unified_rgb_space_stream_ids_and_K_rescaling` (`tests/test_g0_admission.py:1923`, verifies direct raw-RGB parity of `forward_unified(rgb_raw)` against two-input `forward(rgb_qwen, rgb_da3)` to `<= 1e-5`).
  - **GPU-5 receipt fields:** Two-input training/inference path verified with `0.0` cold-reload parity.

- [x] **P1.6 — Distinguish decoder parity from multimodal-parent parity + fix visual rotary protection.**
  - **Source fixes:**
    - `spatial_v2/stage2_model.py:131, 168, 1730–1736, 1799–1804, 1840–1846` protects BOTH `visual.rotary_pos_emb.inv_freq` and `language_model.rotary_emb.inv_freq` in strict FP32 (recomputed in FP32 and preserved across `.to()`/`.bfloat16()`/reload).
    - `spatial_v2/stage2_model.py:2193–2200` and `tests/test_g0_admission.py:290–291` explicitly scope the gate-0 claim as **decoder-level parent parity** (`Qwen3_5TextModel.forward(inputs_embeds=...)` with flat 1D `position_ids`), distinct from HF processor 2D/3D grid `get_rope_index` multimodal MRoPE.
  - **Regression tests:** `test_gate_zero_parent_logit_parity` (`tests/test_g0_admission.py:290`), `test_p0_3_p0_4_fp32_sentinel_restore_and_forward_hook_verification` (`tests/test_g0_admission.py:1077`).
  - **GPU-5 receipt fields:** `fp32_protection.rotary_inv_freq_dtypes_reloaded={text_rotary_emb: "torch.float32", vision_rotary_pos_emb: "torch.float32"}`.

- [x] **P1.7 — Make VLA training and inference use the same contract.**
  - **Source fixes:**
    - `spatial_v2/stage2_model.py:2297–2315, 2459–2507, 2682–2720` factors out `_build_flow_expert_conditioning` so `FlowExpert` receives the EXACT same `geo_tokens`, `t_goal`, and `flow_mem_mask` during BOTH inference (`sample_actions`) and training (`compute_loss`).
    - `spatial_v2/vla_expert.py:326–330` supervises `QwenOFTHead.action_log_std_head` directly via heteroscedastic Gaussian NLL (`l_l1 + 0.1 * l_nll`).
    - `spatial_v2/stage2_model.py:2584–2692` and `spatial_v2/train_stage2.py:723–728, 830–836` fail closed with `ValueError` when a VLA head is enabled on a batch/dataset lacking matching action/navigation targets (or with mismatched shapes), and synchronize synthetic VLA generator dims/head mode with `model.vla_head_cfg`.
  - **Regression tests:** `test_p1_7_vla_log_std_nll_vla_valid_mask_and_custom_dims` (`tests/test_g0_admission.py:1985`, verifies `action_log_std_head` NLL gradient, `vla_valid` masking, BF16 custom-dim `FlowExpert`, identical `geo_tokens`+`t_goal` in `FlowExpert` inference, and fail-closed missing/bad-shape VLA targets).
  - **GPU-5 receipt fields:** `training_step.loss_components.l_vla_aux=2.38659`, `training_step.grad_norms.qwen_oft_log_std=22.161208`, `export_and_cold_reload.parity.actions_mean_max_abs_diff=0.0`.

- [x] **P1.8 — Keep robot-frame uncertainty in the robot frame.**
  - **Source fixes:**
    - `spatial_v2/native_slots.py:249–304, 545–550, 597–612` computes full `3x3` per-slot covariance `cov3x3_view`, rotates it into robot base frame via `Sigma_base = R_wb @ Sigma_world @ R_wb^T` for both clip and causal paths, derives rotated `cov_diag_base` and `extent_3d`, and encodes robot-frame covariance into entity slots.
  - **Regression tests:** `test_p1_8_rotated_robot_frame_covariance_and_overlap_guard` (`tests/test_g0_admission.py:2153`, verifies 90° Z rotation swaps unequal X/Y variances and extents both in `_transform_to_robot_base` and end-to-end `GeoControlSlots`).
  - **GPU-5 receipt fields:** `fp32_protection.geometry_submodules_inside_fsdp2_forward.geo_slots`, `training_step.grad_norms.geo_slots=25.14969`.

- [x] **P1.9 — Remove silent configuration and checkpoint fallbacks.**
  - **Source fixes:**
    - `spatial_v2/stage2_model.py:470–513` (`CorrespStemFrontend`) and `:664–671` (`DA3NestedBridge`) refuse silent tiny/compact fallback when `tiny=False` unless `allow_compact_fallback=True` is explicitly passed.
    - `spatial_v2/stage2_model.py:2007–2011` uses frozen `scale_donor.log_gamma_donor` live without multiplying by `0.0`.
    - `spatial_v2/stage2_model.py:3151–3175` (`from_unified_config`) preserves `use_4d_flow`, `use_scale_anchor`, `vla_chunk_size`, `vla_action_dim`, `vla_proprio_dim`, and `detach_vla_backbone`.
    - `spatial_v2/train_stage2.py:678–684` configures `DDP(..., find_unused_parameters=True)` for conditional branches unused in ordinary single-window clips.
  - **Regression tests:** `test_no_silent_fallback_and_registry_unified_contract` (`tests/test_g0_admission.py:867`), `test_p1_9_no_dead_scale_donor_and_use_4d_flow_toggle` (`tests/test_g0_admission.py:2233`).
  - **GPU-5 receipt fields:** Real Arm C trunk (`84` delta keys) and real Qwen3.5-9B weights loaded with zero fallback.

- [x] **P1.10 — Evaluate trained heads and label receipts by what they measure.**
  - **Source fixes:**
    - `spatial_v2/fast_eval.py:280–395, 588, 614–627` adds `--bundle-dir` and `--mode native_k1` (`eval_k1_native_bundle`) to evaluate cold-loaded trained consolidated bundles (zero `da3_metric`).
    - `spatial_v2/fast_eval.py:399–575` accepts `bundle_dir` in `eval_habitat_e0_fov`, tags `heads_trained=True|False` and `weights_source` explicitly, and times single-pass `raw_latency_batch1_ms` and `fovfix_latency_batch1_ms` separately (also resolving the P2 paired-latency concern).
    - `spatial_v2/tests/test_g0_admission.py:428–543` runs real BF16 forward/backward + AdamW step on `model.bfloat16()` AND forwards `reloaded_bf16` (finite logits, geometry, and actions with `1.0001` preserved).
  - **Regression tests:** `test_p1_10_fast_eval_trained_bundle_vs_untrained_flag_and_separate_latency` (`tests/test_g0_admission.py:2282`), `test_48_deltanet_fp32_load_forward_export_reload` (`tests/test_g0_admission.py:370`).
  - **GPU-5 receipt fields:** Full real-weights GPU-5 receipt `g0_v2_gpu5_fsdp2_receipt.json` (`status="PASS"`, real 9.6B bundle exported and cold-forwarded offline).

---

## Additional P2 Cleanups Applied

- `spatial_v2/train_stage2.py:686–688` measures `weights_vram_gib` AFTER FSDP2 sharding so `post_fwd_vram_gib - weights_vram_gib` compares post-sharding allocations on a single basis, and `project_4xh100_fsdp2_vram` (`:162`) explicitly tags `"is_analytical_projection": true`.
- `spatial_v2/fast_eval.py:515–534, 571–573` separates single-pass `raw_latency_batch1_ms` and `fovfix_latency_batch1_ms`.
