# Lane: `spatial_v2_v11/build_stage3_core` — Build Ahead Stage-3 Native Zero-Tool QA SFT Core (`AuxSlotReadout`, `slot_intervention`, `generate_zero_tool`, `train_stage3.py`, `orchard_stage3_launch.sh`)

## Context
Orchard `4x H100` Stage-2 (`JOB_ID=177075`, `1,000` steps) is actively training right now (~3.85 hr, ETA ~13:02 ET) and will export `gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/consolidated_bundle/`. We are building Stage-3 ahead of need so Stage-3 launches on Orchard `4x H100` the instant Stage-2 finishes!

## Strict File Scope (Zero Overlap With `build_stage3_eval`!)
ONLY edit/create these files inside `/scratch/jjyeung/orch_home_distill/spatial_v2/`:
- Edit: `spatial_v2/config.py`, `spatial_v2/native_slots.py`, `spatial_v2/stage2_model.py`
- Create: `spatial_v2/stage3_data.py`, `spatial_v2/train_stage3.py`, `spatial_v2/orchard_stage3_launch.sh`, `spatial_v2/tests/test_stage3_core.py`
- NEVER edit `eval_g3_gate.py`, `eval_7bench_qa.py`, `orchard_eval_qa_launch.sh`, `work_nav_e2e_vla/`, `work_vla_libero_s2/`, or existing `train_stage2.py`/`orchard_stage2_launch.sh`!

## Exact Architecture & Contract Requirements
1. **Default-Off `AuxSlotReadout` (`native_slots.py`, `stage2_model.py`, `config.py`):**
   - Inspect `/scratch/jjyeung/orch_home_distill/work_bs4_counterfactual_slots/` (read-only) to port the promoted `Arm R2` `AuxSlotReadout` design (lightweight auxiliary readout head over `QueryConditionedSE3RelationalSlots` + `StructuredSE3ControlSlots` for dense chiral/orientation/relative-size/count supervision during Stage-3 QA+twin training).
   - Gate behind default-off `use_aux_slot_readout: bool = False` in `config.py` and `SpatialV2Model` (`0` extra params and exact `0.0` legacy parity when disabled; safe for loading Stage-2 consolidated bundles that have `use_aux_slot_readout=False` into Stage-3 with `use_aux_slot_readout=True` via strict-minus-new-aux-head warm load!).
2. **`slot_intervention_mode` Hook (`stage2_model.py`):**
   - Support `slot_intervention_mode: str = "none"` (`"none"`, `"shuffle"`, `"zero"`) in `SpatialV2Model.forward`, `forward_unified`, and `generate_zero_tool`.
   - When `"none"`: exact `0.0` diff vs existing path.
   - When `"shuffle"`: deterministic seeded permutation of slot tokens across spatial slots/views (or batch/slot indices cleanly when `B=1`!) before LM injection so `G3` can measure paired `slot_shuffle_drop >= 10 pp` on batch-1 inference!
   - When `"zero"`: zeroes injected slot tokens before LM injection.
3. **`generate_zero_tool()` with KV Cache (`stage2_model.py`, `transformers==5.3.0` + `torch==2.6.0` safe!):**
   - Implement `SpatialV2Model.generate_zero_tool(rgb_da3, rgb_qwen, input_ids, attention_mask, ..., max_new_tokens=64, temperature=0.0, slot_intervention_mode="none", frame_indices=None, ...)` returning `{"generated_ids": Tensor, "texts": list[str] | None, "prefill_ms": float, "decode_ms": float, "z_final": ...}`.
   - Single visual + `Arm C` + `L8 QMG` + `SE3` slots + `QueryConditionedSE3RelationalSlots` prefill with explicit `allow_full_prompt_slots=True` (strictly prompt-only input, zero gold tokens, `WholeVisMask` strictly `0.0` in eval!), then greedy KV-cached autoregressive decoding reusing `past_key_values` (MUST work with Orchard `e_sv`'s `transformers==5.3.0` `DynamicCache` / `Qwen3_5DynamicCache` and explicit `cache_position`!).
   - Verify exact logit parity (`max_abs_diff < 1e-4` in fp32) between 1-step KV-cached decoding and full uncached recomputation!
4. **Stage-3 Trainer & Data (`stage3_data.py`, `train_stage3.py`, `orchard_stage3_launch.sh`):**
   - `train_stage3.py`:
     - Cold-loads a verified **Stage-2 consolidated bundle** (`--init-bundle <dir>`), checking `da3_metric_exported == False`, `72/72` FP32 GDN, rotary `inv_freq` FP32, and recording step-0 `base_vision_sha256`!
     - Keeps base Qwen3.5 ViT + merger **strictly frozen** (`--freeze-qwen-vision`, default `True`, asserting `base_vision_trainable == 0` at step 0 and bit-identical `base_vision_sha256` at end!) while training rank-16 tail `vision_lora`, `Arm C`, `QMG`, `SE3` + relational slots, optional `AuxSlotReadout`, and low-LR LLM (`--lm-lr 2e-6 --frontend-lr 3e-6 --head-lr 5e-5`, `slot_gate` `3x`).
     - Supports FSDP2 (`torch==2.6.0` PyTree-safe, reusing `apply_fsdp2_mixed_precision` + `72/72` FP32 GDN protection!).
     - Mixes zero-tool `E05 v2` (`5,476` matched zero-tool traces, zero `<tool_obs>` assertion!) + optional paired counterfactual twins (`GaugeTwin` / chiral/yaw/rel-size pairs when enabled) + active geometry/grounding replay (`K1` + `Hab-MultiFOV` + `Dyn4D` + `stage1b_mask_targets`, default replay fraction `0.25` so geometry never regresses!).
     - Keeps `whole_vis_mask_prob=0.25` train-only (`0.0` eval).
     - Exports ONE sealed consolidated bundle (`--export-bundle-dir`, `da3_metric_exported=False`, `72/72` FP32 GDN, `model_consolidated.safetensors`, tokenizer, `manifest.json` with exact `stage="stage3_qa_sft"`, `parent_bundle_sha256`, `base_vision_sha256`, `trained_subsystems`), followed by isolated offline cold-reload verification!
   - `orchard_stage3_launch.sh`:
     - Mirror the hardened `orchard_stage2_launch.sh` pattern (Orchard `e_sv` Python, `/tmp` staging `>= 300 GiB`, `spatial_v2_code_s3_v11.tar.zst`, downloads Stage-2 bundle from `GCS_S2_BUNDLE_URI=gs://cmu-gpucloud-jjyeung/spatial_v2/s2_v11_final/consolidated_bundle` + `stage2_data_v1/` replay + `E05 v2`, runs FSDP2 Stage-3 training, offline cold-reload verify, fail-closed GCS upload to `gs://cmu-gpucloud-jjyeung/spatial_v2/s3_v11_final/`). Pass `bash -n`!
5. **Verification (`trinity-2-28.ib`, `CUDA_VISIBLE_DEVICES=""`):**
   - Write `spatial_v2/tests/test_stage3_core.py` covering:
     (a) `AuxSlotReadout` default-off `0.0` parity + enabled grad flow & bundle warm-load from a Stage-2 bundle (`use_aux_slot_readout=False -> True`);
     (b) `slot_intervention_mode="shuffle"` and `"zero"` produce nonzero logit change on batch-1 while `"none"` is exact `0.0` parity;
     (c) `generate_zero_tool()` KV-cache vs full-forward logit parity + `WholeVisMask=0.0` in eval + `transformers 5.3.0` explicit `cache_position`;
     (d) 2-rank CPU FSDP2 Stage-3 tiny run from a Stage-2 bundle -> frozen base ViT SHA-256 unchanged -> consolidated export -> offline cold-reload parity (`< 1e-5` / `0.0`) + `72/72` (or all tiny) FP32 GDN;
     (e) zero `<tool_obs>` assertion in `stage3_data.py`.
   - Sync ONLY modified/created files in `spatial_v2/` to `trinity-2-28.ib` via `.ib` tar pipe and run BOTH `test_stage3_core.py` AND all existing `spatial_v2/tests/` (`>= 76` existing + new tests, **100% PASS**) with `/scratch/jjyeung/envs/p1cpu/bin/python -m pytest -q`.
   - Report back in <= 15 lines with changed/created files, pytest pass counts, and `bash -n` status.

## Hard Constraints
- NEVER upload over `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst` (Stage-3 uses `spatial_v2_code_s3_v11.tar.zst`).
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER touch `eval_g3_gate.py`, `eval_7bench_qa.py`, `work_nav_e2e_vla/`, or `work_vla_libero_s2/`.
- NEVER touch GPUs on `trinity-2-28`.
