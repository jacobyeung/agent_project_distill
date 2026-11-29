# Brief: Add `--hf-prefill-answer` (`HF_PREFILL_ANSWER`) & Truncation Telemetry to `eval_7bench_qa.py` + `orchard_eval_qa_launch.sh`

## Context
In Orchard `JOB 177354` (`B0` `Qwen3.5-9B`, `HF_FORMAT_INSTRUCTION=1`, `MAX_NEW_TOKENS=128`, `HF_THINK_MODE=nothink`), `Qwen3.5-9B` ignored `"Do not explain."` on `4,449 / 8,865` (`50.2%`) items, wrote multi-step prose (`"Based on the provided images..."`), and ran out of the 128-token budget before emitting `<answer>...</answer>` (`parse_none_count=2,655`).
We need an apples-to-apples, 0%-truncation direct-answer evaluation mode (`--hf-prefill-answer` / `HF_PREFILL_ANSWER=1`) strictly matched to direct-answer `Spatial-V2` (32-token budget, zero test-time CoT), while keeping `--no-hf-prefill-answer` (e.g., `MAX_NEW_TOKENS=512` free-form CoT mode) 100% supported for dual-protocol reporting.

## Constraints (STRICT)
- **NO file deletions** (`rm`, `rmdir`, `unlink`, `os.remove`, `shutil.rmtree`, `git clean`, etc. are strictly banned). Never create temp files you need to delete; use `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/` or `mktemp` inside `/tmp`.
- **NO Git commands** (orchestrator is the sole Git owner).
- **DO NOT overwrite GCS `spatial_v2_code_s3_v11.tar.zst` yet!** `JOB 177412` (`B1` `m544`) is currently running/staging on Orchard using the current GCS tar (`sha256 8a0e72fd...`). Stage and verify the rebuilt tar **locally only** at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/spatial_v2_code_s3_v11_prefill.tar.zst` (+ `.sha256`) so the orchestrator can upload it safely after verifying `177412` is past staging.
- **NO Orchard Slurm submissions, NO GPU usage** (CPU-only tests; if using `trinity-2-28` CPU envs `p1cpu`/`tf530`, NEVER touch any GPU).
- Keep all edits minimal, clean, and strictly inside `/scratch/jjyeung/repo_distill_push/spatial_v2/`.

## Exact Requirements
1. **`/scratch/jjyeung/repo_distill_push/spatial_v2/eval_7bench_qa.py`:**
   - Add CLI flag `--hf-prefill-answer` / `--no-hf-prefill-answer` (`action=argparse.BooleanOptionalAction, default=False`).
   - Wire `prefill_answer: bool = False` into `HFBaselineAdapter.__init__`:
     - In `generation_settings()`: include `"hf_prefill_answer": self.prefill_answer`.
     - In `render_chat(prompt, n_images)`: after `apply_chat_template(..., add_generation_prompt=True)` (and after `think_mode == "strip"`), if `self.prefill_answer` is `True`, append `"<answer>"` to the rendered text (so the assistant turn begins immediately inside `<answer>`).
     - In `generate(...)`:
       - When `self.prefill_answer` is `True`, pass `stop_strings=["</answer>"]` and `tokenizer=tok` to `self.model.generate(...)` (if `self.model.generate` raises `TypeError` because a mock/custom model does not accept `stop_strings`/`tokenizer`, fall back cleanly to calling `self.model.generate(**inputs, do_sample=False, num_beams=1, max_new_tokens=self.max_new_tokens)`).
       - Decode `new_ids` with `skip_special_tokens=True` as `decoded_new`. When `self.prefill_answer` is `True`, prepend `"<answer>"` to form `text = "<answer>" + decoded_new` (keep `assert_zero_tool_text(text)`).
       - Compute `truncated`: when `self.prefill_answer` is `True`, if `"</answer>"` is present in `decoded_new` (case-insensitive), `truncated = False` (answer closed cleanly on stop string); otherwise `truncated = (n_new >= self.max_new_tokens)`. When `self.prefill_answer` is `False`, keep exact existing behavior (`truncated = (n_new >= self.max_new_tokens)`).
   - Update `_answer_segment(text)`:
     - Keep existing `_THINK_RE` strip + `_TAG_RE.findall(t)` -> `m[-1].strip()` unchanged.
     - If `_TAG_RE` finds no closed tag AND the stripped text starts with an unclosed `<answer>` or `<MCQ_answer>` opening tag (e.g., `"<answer>B"` when prefill emitted `"B"` + EOS without `</answer>`), strip that single leading opening tag (`re.sub(r"^<(?:MCQ_)?answer>\s*", "", t, count=1, flags=re.IGNORECASE)`).
     - Verify this does NOT break any existing parser behavior (and that `"<answer>Based on the image..."` still yields `None` in `parse_mcq_letter` and does NOT falsely parse).
   - Update `_resolve_max_new_tokens(args, hf)`:
     - If `args.max_new_tokens is not None`, return `int(args.max_new_tokens)`.
     - If `hf` and `bool(getattr(args, "hf_prefill_answer", False))`, return `BUNDLE_DEFAULT_MAX_NEW_TOKENS` (`32`).
     - If `hf`, return `HF_DEFAULT_MAX_NEW_TOKENS` (`128`).
     - Else (`bundle`), return `BUNDLE_DEFAULT_MAX_NEW_TOKENS` (`32`).
   - In receipt/merge summaries (`merged_receipt.json` / shard receipts): add `"non_truncated_count"` and `"truncation_rate"` alongside existing `"truncated_count"` and `"truncation_unknown_count"` (preserving every existing key untouched).
   - Also check the minor Carbon Audit #2 note on `egoexo4d_2ab` timestamps in `spatial_v2/stage3_data.py::build_zero_tool_eval_inputs`: inspect whether timestamps are sawtooth vs monotonic across multi-camera clips and report in the receipt whether a clean fix is needed (only touch `stage3_data.py` if clearly safe and covered by tests; do NOT alter the `Views (1-indexed): [1: cam@MM:SS.s, ...]` prompt header).

2. **`/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_eval_qa_launch.sh`:**
   - Add env var `HF_PREFILL_ANSWER="${HF_PREFILL_ANSWER:-0}"`.
   - When in HF mode (`HF_BASELINE_DIR` or `HF_BASELINE_TAR`):
     - If `HF_PREFILL_ANSWER=1`, pass `--hf-prefill-answer` (and default `MAX_NEW_TOKENS` to `32` if `MAX_NEW_TOKENS` was unset, matching `_resolve_max_new_tokens`).
     - If `HF_PREFILL_ANSWER=0`, pass `--no-hf-prefill-answer` (keeping `MAX_NEW_TOKENS` default `128` when unset).
   - Fail closed if `HF_PREFILL_ANSWER=1` is set in bundle (non-HF) mode.
   - Log `hf_prefill_answer=${HF_PREFILL_ANSWER}` in the startup banner.

3. **Tests (`spatial_v2/test_stage3_eval.py` or appropriate test file):**
   - Add targeted unit tests covering:
     1. `HFBaselineAdapter(prefill_answer=True)` appends `<answer>` in `render_chat` for both `think_mode="nothink"` and `think_mode="strip"`, logs `"hf_prefill_answer": True` in `generation_settings()`.
     2. `generate()` passes `stop_strings=["</answer>"]` + `tokenizer`, falls back cleanly on `TypeError`, prepends `<answer>`, sets `truncated=False` when `</answer>` closes even at `n_new == max_new_tokens`, and sets `truncated=True` when `n_new == max_new_tokens` without `</answer>`.
     3. `_answer_segment` + `parse_mcq_letter` / `parse_number` / `parse_label` handle `"<answer>B</answer>"`, `"<answer>B"` (unclosed EOS), `"<answer>1.5"`, multi-paragraph CoT ending in `"<answer>C</answer>"`, and reject truncated prose `"<answer>Based on the images, I see..."` (`None` for MCQ).
     4. `_resolve_max_new_tokens` defaults (`32` for `hf_prefill_answer=True`, `128` for `hf_prefill_answer=False`, explicit override wins).
     5. `orchard_eval_qa_launch.sh`: `bash -n` + conflict/flag checks for `HF_PREFILL_ANSWER=1` in HF mode vs bundle mode.
   - Run the full stage3 eval test suite in BOTH `p1cpu` (transformers 5.12.1) and `tf530` (transformers 5.3.0) on `trinity-2-28` (CPU-only, copying or syncing edited files to a clean temp dir on `2-28:/tmp` or reading directly if shared, never modifying `2-28` repo state or touching GPUs; verify exact paths first).

4. **Local Tarball Build & Verification (NO GCS upload):**
   - Build `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/spatial_v2_code_s3_v11_prefill.tar.zst` (matching the exact member structure of the current GCS `spatial_v2_code_s3_v11.tar.zst`, NEVER piping `2>&1` into `zstd`/`tar`!).
   - Verify with `zstd -dc <tar> | tar -tf -` (exit 0, expected member count and paths) and write its `.sha256` sidecar file.

5. **Receipt:**
   - Write a concise receipt to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_add_hf_prefill_answer.md` listing edited files, test pass counts in both envs, local tarball path + byte size + sha256, and `egoexo4d_2ab` timestamp audit note.
