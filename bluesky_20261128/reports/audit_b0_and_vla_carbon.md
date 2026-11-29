# Independent Cross-Check Audit (`#34–#39`)

## Summary Verdict
- **Area 1 — B0 HF Baseline Adapter & `dev_twins` / `egoexo4d_2ab` Eval (`#39`):** **`FAIL`** (2 P0s, 2 P1s — B0 is penalized by an uninstructed prompt + 32-token cap + prose-hostile parsers vs SFT `Spatial-V2`; `egoexo4d_2ab` drops camera/time labels and rejects `;`-formatted `2B-3` answers. Sealed-bundle infra on `vsi5130/revsi999/vsti450/dsi/dev_twins` is clean.)
- **Area 2 — Stage-4a Single-Forward Paired LIBERO VLA (`#34–#38`):** **`CONDITIONAL`** (0 P0s, 4 P1s — single-forward `[clean; aug]` math, FSDP2 FP32 policy, and PyAV RGB decoding are verified clean; launcher multi-cell summary overwrite and `GCS_LIBERO_TAR` / `vla_valid=False` edge cases require targeted fixes.)

---

## P0 Findings

1. **Silent Scientific Bias Against Vanilla B0 (`Qwen3.5-9B`): Uninstructed Bare Prompt + `max_new_tokens=32` Truncation + Prose Parser Collisions**
   - **Location:** `spatial_v2/eval_7bench_qa.py:305-314, 327-344, 900-915, 1582`; `spatial_v2/orchard_eval_qa_launch.sh:61` (vs `spatial_v2/stage2_data.py:723`).
   - **Mechanism:** `Spatial-V2` was SFT-trained (`stage2_data.py:723`) on bare prompts to emit `<answer>{ans}</answer><|im_end|>` on token 1 (`<10` tokens), which `_answer_segment` (`eval_7bench_qa.py:236-238`) isolates cleanly. `HFBaselineAdapter.render_chat` (`eval_7bench_qa.py:900-915`) sends vanilla `Qwen3.5-9B` the same bare questions (`vsi5130`, `revsi999`, `vsti450`, `dsi`, `dev_twins` carry no conciseness or `<answer>` format instruction) under `--max-new-tokens 32` (`eval_7bench_qa.py:1582`, `orchard_eval_qa_launch.sh:61`). Even with `enable_thinking=False` (`nothink`), an un-finetuned chat VLM answering open-ended spatial questions routinely emits explanatory prose first, triggering three systematic B0 penalties:
     1. **32-token cutoff:** Explanations >32 tokens truncate before the final answer (`parse_mcq_letter` -> `None` -> `0.0`).
     2. **Closed-set label collision (`dev_twins`):** `parse_label` (`eval_7bench_qa.py:327-344`) requires a literal `:` or `-` after `answer is` (`r"answer\s*(?:is)?\s*[:\-]"`, unlike `parse_number`'s `[:\-]?` at line `305`) and scans the full text for `label_set` words; any comparative prose naming both options (e.g., `"The whiteboard is larger than the mug"` or `"The answer is whiteboard"`) yields `len(labels) == 2` -> `None` -> `0.0`.
     3. **Trailing-number capture (`vsi5130`, `revsi999`, `dev_twins`):** Without `<answer>` or `"answer is"`, `parse_number` (`eval_7bench_qa.py:308-314`) takes `nums[-1]`, extracting trailing frame refs or `3D` (e.g., `"~3.6 inches in frames 1, 6, and 11"` -> `11.0`).
   - **Exact Trigger:** Default B0 run (`HF_BASELINE_DIR=...`, `MAX_NEW_TOKENS=32`, `HF_THINK_MODE=nothink`) on `vsi5130`, `revsi999`, `vsti450`, `dsi`, or `dev_twins`.

2. **`egoexo4d_2ab` Silent Corruption: Stripped Camera/Time Grounding, Dropped Query Timestamps, and `2B-3` Semicolon Rejection**
   - **Location:** `spatial_v2/stage3_data.py:797-799, 1160-1176, 1201, 1211, 1341-1342`; `spatial_v2/eval_7bench_qa.py:272`.
   - **Mechanism:**
     1. `_resolve_frame_list` (`stage3_data.py:797-799`) resolves per-frame `frame_cameras` (`aria03`, `cam01..04`) and `timestamps` (seconds), yet `select_zero_tool_eval_views` (`line 1211`) drops both from `prompt`, prepending only `"Frame indices (1-indexed): [1, 3, ...]"`. Prompts query named cameras and `MM:SS.s` times (`"At 00:58.2 ... cam01 ... Facing as the wearer faces at 01:56.2 ... cam04"` and `2B-4` pinned `exo_refs` at slots `31, 32`), leaving views unidentifiable. Further, on 30-frame `2A` `multiview_sync` packets (`5 cams x 6 times`), `select_anchor_views(30, 16)` (`line 1201`) picks `[0,2,4, 6,8,10, ...]`, dropping `aria03`'s and `cam01`'s final query timestamp (`idx=5, 11`), while `build_zero_tool_eval_inputs` (`lines 1341-1342`) passes sawtooth `timestamps` alongside monotonic single-stream `frame_indices`.
     2. `egoexo4d_2ab` `2B-3` prompts instruct `"Answer as '<letter>; <metres>'"` (`answer_type="mcq"`). `parse_mcq_letter` (`eval_7bench_qa.py:272`) uses `r"^\(?([A-Za-z])\)?(?=[\.\):,]|\s|$)"` without `;`, so compliant outputs like `"A; 1.5"` return `None` and score `0.0`.
   - **Exact Trigger:** Running `eval_7bench_qa.py` (`Spatial-V2` or `B0`) with `--benchmarks egoexo4d_2ab`.

---

## P1 Findings

1. **Multi-Cell Launcher Loop Overwrites `eval_summary.json` and Drops `paired_cam_drop_pp`**
   - **Location:** `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh:79, 370-372, 390-411`; `work_vla_libero_s2/eval_spatial_v2_libero.py:931-954`.
   - **Mechanism:** The per-cell loop invokes `eval_spatial_v2_libero.py` twice with the same `--out-dir "${EVAL_DIR}"`. The second invocation (`plus_camera:libero_spatial`) unconditionally overwrites `${EVAL_DIR}/eval_summary.json` (`eval_spatial_v2_libero.py:954`), erasing `libero_spatial:50` from `eval_summary.json["cells"]` and forcing `paired_cam_drop_pp` (`line 934`) to `null` (raw per-cell JSONLs survive in subdirs).
   - **Exact Trigger:** Default Orchard eval (`RUN_EVAL=1`, `EVAL_CELLS="libero_spatial:50,plus_camera:libero_spatial"`) when `LIBERO_MASTER_ROOT` or `LIBERO_PLUS_ROOT` exists.

2. **`run_paired_vla_microstep` Leaks Live Consistency Gradients and Corrupts Metrics When All Rows Have `vla_valid=False`**
   - **Location:** `work_vla_libero_s2/train_spatial_v2_libero.py:782-785, 819-831, 836-845`.
   - **Mechanism:** When `has_any_valid == False` (`keep` all `False`), `loss_model` and `w_vla` (`line 819`) zero out, but `+ 0.5 * l_pair_extra` (`line 830`) remains ungated, backpropagating live paired consistency gradients on invalid rows. Simultaneously, `sel` (`line 836`) becomes `None`, feeding invalid targets into `compute_decomposed_vla_metrics` (`lines 837-845`).
   - **Exact Trigger:** Any paired VLA microbatch where `gpu_batch["vla_valid"].any()` is `False`.

3. **`GCS_LIBERO_TAR` Mode Leaves `SUBSET_JSON` Unset, Skipping Preflights and Failing on Trinity-Only Default Path**
   - **Location:** `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh:28, 230-243, 251, 265, 338-341`; `work_vla_libero_s2/libero_contact_dataset.py:61, 560-590`.
   - **Mechanism:** Setting `GCS_LIBERO_TAR` bypasses lines `238-243`, leaving `SUBSET_JSON` empty. Both subset (`line 251`) and AV1 decode (`line 265`) preflights silently skip, and `resolve_subset_spec` (`libero_contact_dataset.py:560-590`) falls back to Trinity-only `DEFAULT_LOCAL_SUBSETS_DIR` (`/scratch/jjyeung/preserved_20261128/...`, `line 61`), raising `FileNotFoundError` after staging 43 GB unless the tar embeds `subsets/${SUBSET}.json`.
   - **Exact Trigger:** Running `orchard_vla_libero_s2_launch.sh` on Orchard with `GCS_LIBERO_TAR` set (per usage header line `28`) and `SUBSET_JSON` unset.

4. **Cumulative `optimizer_steps=30` & Inherited `trained_subsystems` Across Stages (Root Cause of 20-Step Smoke Reporting 30)**
   - **Location:** `work_vla_libero_s2/train_spatial_v2_libero.py:544-545, 1116-1117`; `spatial_v2/train_stage2.py:784-786`.
   - **Mechanism:** `optimizer.step()` runs once per step (`20` steps). Unlike `train_stage3.py:625-626` (which resets `optimizer_steps = 0` and `trained_subsystems`), Stage-4 inherits `s2.optimizer_steps = 10` and `s2.trained_subsystems = True` flags from the 10-step parent via `cold_load_consolidated_bundle` (`train_stage2.py:784-786`) and increments `10 + 20 = 30` (`line 1116`). Frozen Stage-4 subsystems retain parent `True` flags in exported provenance.
   - **Exact Trigger:** Cold-loading any parent bundle with `optimizer_steps > 0` into `train_spatial_v2_libero.py`.

5. **`NoExternalCallsGuard` Rejects Conda/Versioned `$CC` on Cold Triton Cache; `--hf-image-size < 256` Silently Upscales**
   - **Location:** `spatial_v2/eval_7bench_qa.py:138-169, 923, 1014`; `spatial_v2/orchard_eval_qa_launch.sh:98`.
   - **Mechanism:** (a) `_TOOLCHAIN_BINARIES` (`lines 138-140`) checks exact basename, so a cold `/tmp` `TRITON_CACHE_DIR` (`orchard_eval_qa_launch.sh:98`) spawning Conda `$CC` (`x86_64-conda-linux-gnu-cc`) or `gcc-11` from `/triton/` raises `ZeroToolViolation`. (b) Default `320x320` is exact, but `--hf-image-size < 256` (`H*W < 65536`) is silently upscaled back to `256x256` by Qwen's `image_processor` (`do_resize=True`).
   - **Exact Trigger:** (a) Cold Triton JIT with triplet/versioned `$CC`; (b) `--hf-image-size 128` (or `<256`).

---

## Verified Clean Checks
- **B0 vs `Spatial-V2` Pixel & View Parity (`320x320`):** Shared `select_zero_tool_eval_views`, PIL `BILINEAR` `(320, 320)` resize, post-resize `hflip`, `20x20` merged patch grid (`100` `<|image_pad|>` tokens/view), and explicit `mm_token_type_ids=1` M-RoPE positions (`eval_7bench_qa.py:920-937, 991-1072`; `stage3_data.py:1229-1249`).
- **HF Staging, `dev_twins` Gold-Free Extraction, & `merge` Guards:** Mutually exclusive bundle/HF flags, `cp -rL` preserving `models--Org--Name/snapshots/<rev>`, `k1_stage2_bundle.tar` extracting only `manifest_train_clean.json` + `frames` (no `gt/`), `dev_twins` (`1081` items, zero gold leak), and fail-closed `cmd_merge` shard identity/hash checks (`orchard_eval_qa_launch.sh:173-185, 318-346, 375-383`; `eval_7bench_qa.py:62, 1428-1492`).
- **Single-Forward `[clean; aug]` VLA Parity (`vla_valid=True`):** Zero cross-batch coupling across ViT, `ArmCNativeFrontend`, `StructuredSE3ControlSlots`, `LearnedGeoToBaseSE3Aligner`, LM, and `QwenOFTHead`; `[m; m]` mask broadcast and `loss_model + 0.5*w_vla*l_pair_head + 0.5*l_pair_extra` (`train_spatial_v2_libero.py:685-830`) match two-forward losses and gradients to `1e-5` in one autograd pass.
- **FSDP2 FP32 Check, PyAV RGB Decoder, & Per-Cell `LIBERO_CONFIG_PATH`:** `geo_to_base.py:385` (`reduce_dtype not in (None, torch.float32)`), `libero_contact_dataset.py:737-775` (`rgb24` sequential decode matching `COLOR_BGR2RGB`, fail-closed on 0 frames), and `orchard_vla_libero_s2_launch.sh:282-305, 359-366, 394-411` (`/tmp` `libero_cfg_{master,plus}` isolation and verified GCS uploads) are all clean.
