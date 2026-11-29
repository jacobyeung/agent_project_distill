# Lane: `spatial_v2_v11/fix_carbon_audit2_b0_ego_vla` — Remediate All 2 P0s + 5 P1s from Carbon Audit #2 (`#34–#39`)

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_b0_and_vla_carbon.md`. Every finding below has exact `file:line` citations there.

## Exact Fixes Required (ZERO Orchard Jobs, ZERO Git, ZERO Deletions!)

### 1. P0-1: Scientifically Fair Vanilla `B0` (`HFBaselineAdapter`) + Parser Hardening
- **`spatial_v2/eval_7bench_qa.py`:**
  - Add `--hf-format-instruction` (default ON in `HFBaselineAdapter`, opt-out `--no-hf-format-instruction`): append a concise, benchmark-independent output-format instruction to the user turn (e.g., `"Respond ONLY with your final answer inside <answer>...</answer> tags (e.g., <answer>A</answer> for multiple-choice, <answer>1.5</answer> for numeric, or <answer>label</answer> for a short label). Do not explain."`) and record `hf_format_instruction: bool` in `hf_generation` receipt metadata.
  - Fix `parse_label` (`eval_7bench_qa.py:327-344`): relax `r"answer\s*(?:is)?\s*[:\-]"` to `r"answer\s*(?:is)?\s*[:\-]?"` (matching `parse_number`), so `"The answer is whiteboard"` parses cleanly.
  - Record `parse_none_count` and `truncated_count` (items where generated token count reached `max_new_tokens`) in shard and merged receipts so any cutoff/parse failure is immediately observable!
- **`spatial_v2/orchard_eval_qa_launch.sh`:**
  - In HF baseline mode (`HF_BASELINE_DIR` set), default `MAX_NEW_TOKENS="${MAX_NEW_TOKENS:-128}"` (instead of `32`!), while keeping sealed-bundle default at `32` (both overridable).

### 2. P0-2: `egoexo4d_2ab` Multi-Camera Grounding + `2B-3` Semicolon Parser
- **`spatial_v2/stage3_data.py` (`select_zero_tool_eval_views`):**
  - When `frame_cameras` and/or per-frame `timestamps` exist (multi-camera items like `egoexo4d_2ab`), include exact per-view camera + `MM:SS.s` timestamp labels in the prompt header (e.g., `"Views (1-indexed): [1: aria03@00:58.2, 2: cam01@00:58.2, ...]"`) instead of dropping them! Keep single-camera benchmarks' header (`"Frame indices (1-indexed): [...]"`) unchanged so Stage-2/3 SFT formatting stays identical.
  - When a multi-camera packet (`len(set(frame_cameras)) > 1`) is subsampled to `num_views < len(frames)`, ensure every distinct camera's **first and last** timestamp frame (in addition to `pinned_indices`) is preserved in the selected views so query start/end timestamps per camera are never silently dropped!
- **`spatial_v2/eval_7bench_qa.py` (`parse_mcq_letter`, `:272`):**
  - Add `;` to the delimiter lookahead (`(?=[\.\):,;]|\\s|$)`) so compliant `2B-3` outputs like `"A; 1.5"` parse cleanly to `"A"`.

### 3. P1-5: Cold Triton Conda/Versioned `$CC` + `--hf-image-size < 256`
- **`spatial_v2/eval_7bench_qa.py`:**
  - In `_is_triton_toolchain_call` (`:138-169`), match triplet/versioned compiler basenames (`gcc`, `g++`, `cc`, `clang`, `ld`, `ptxas`, `cuobjdump`, `nvdisasm`, `ldconfig` plus patterns like `*-gcc`, `*-g++`, `*-cc`, `*-clang`, `*-ld`, `gcc-*`, `g++-*`, `clang-*`) while STILL requiring a `/triton/` ancestor stack frame!
  - In `ImageOnlyVLProcessor` (`:1014`), when `--hf-image-size < 256`, pass `do_resize=False` (or matching `size={"shortest_edge": ..., "longest_edge": ...}`) to the image processor so pre-resized PIL images are never silently upscaled back to `256x256`.

### 4. P1-1, P1-2, P1-3, P1-4: Stage-4a LIBERO (`work_vla_libero_s2/`)
- **P1-1 (`eval_spatial_v2_libero.py:931-954` + `orchard_vla_libero_s2_launch.sh`):** When `eval_spatial_v2_libero.py` writes `${EVAL_DIR}/eval_summary.json`, if `eval_summary.json` already exists from an earlier cell in the same `--out-dir`, merge its `cells` dict with the newly evaluated cell(s) and recompute `paired_cam_drop_pp` across the combined cells (never overwrite/erase earlier cells!).
- **P1-2 (`train_spatial_v2_libero.py:782-845`):** When `not has_any_valid`, gate `+ 0.5 * l_pair_extra` by `0.0` (so zero live gradients flow on invalid batches) and return clean zero/NaN-free valid metrics without feeding invalid targets into `compute_decomposed_vla_metrics`.
- **P1-3 (`orchard_vla_libero_s2_launch.sh:230-265`):** When `GCS_LIBERO_TAR` is set and `SUBSET_JSON` is unset, check `${LIBERO_DATA_DIR}/subsets/${SUBSET}.json` then `${ORCHARD_LIBERO_ROOT}/kit/subsets/${SUBSET}.json` so subset and AV1 decode preflights still run and never fall back to Trinity-only `/scratch` paths.
- **P1-4 (`train_spatial_v2_libero.py:544-545, 1116-1117`):** Record `parent_optimizer_steps` and `parent_trained_subsystems` separately, reset `optimizer_steps = 0` at Stage-4 start (matching `train_stage3.py` so a 20-step run reports `optimizer_steps=20`, `cumulative_optimizer_steps=parent+20`), and report stage-4 trainable subsystems accurately.

### 5. Tests, Sync, Dual-Env Pytest, and Clean Tarball Repacks
- Add targeted unit tests covering EVERY fix:
  - In `spatial_v2/tests/test_stage3_eval.py`: `HFBaselineAdapter` format instruction + `parse_label` (`"The answer is whiteboard"`) + `parse_mcq_letter` (`"A; 1.5"`) + `egoexo4d_2ab` camera@timestamp header & per-camera first/last preservation + triplet `$CC` (`x86_64-conda-linux-gnu-cc`) inside `/triton/` frame + `parse_none_count`/`truncated_count` receipt keys.
  - In `work_vla_libero_s2/test_vla_libero_s2.py`: `eval_summary.json` multi-cell merge + `paired_cam_drop_pp`, `vla_valid=False` zero-gradient check on `l_pair_extra`, and Stage-4 `optimizer_steps` reset + `parent_optimizer_steps`.
- Run `bash -n` on `spatial_v2/orchard_eval_qa_launch.sh` and `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`.
- Sync all edited files to `trinity-2-28.ib` (verify `md5sum`), and run dual-env CPU pytest (`CUDA_VISIBLE_DEVICES=""`) under BOTH `p1cpu` (`5.12.1`) AND `tf530` (`5.3.0`) for `test_stage3_eval.py`, `test_stage3_core.py`, and `test_vla_libero_s2.py`.
- Cleanly rebuild, verify (`zstd -dc | tar -tf -` + re-download `sha256sum -c` — NEVER `2>&1` into `zstd`/`tar`!), and upload BOTH:
  - `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst{,.sha256}` (keep old as `*.prev_m9`)
  - `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst{,.sha256}` (keep old as `*.prev_m9`)
- Write receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_carbon_audit2.md` and report back in `<= 15` lines.

## Hard Constraints
- **ZERO Orchard/Slurm submissions, ZERO GPU use on `2-28`, ZERO deletions (`rm`, `rmdir`, `unlink`), ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
