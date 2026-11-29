# Brief: Remediate All Neon Audit #3 Findings (1 P0 + P1s across `spatial_v2`, `work_vla_libero_s2`, `work_nav_e2e_vla`)

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_prefill_and_vla_evalenv_neon.md` in full first.
Independent `gemini-4-neon` Audit #3 gave `PASS` (`0 P0s`) to Areas 2 and 3, and `CONDITIONAL` (`1 P0` + P1s) to Area 1 (`--hf-prefill-answer`). Fix the P0 and all actionable P1s cleanly, run dual-env tests, and rebuild/verify the affected GCS code tars.

## Constraints (STRICT)
- **NO file deletions** (`rm`, `rmdir`, `unlink`, `os.remove`, `shutil.rmtree`, `git clean`, etc. are strictly banned).
- **NO Git commands** (orchestrator is sole Git owner).
- **NO Slurm job submissions, NO GPU usage** (CPU-only tests on `trinity-2-28` `p1cpu` 5.12.1 and `tf530` 5.3.0 using a fresh temp copy of `trinity-2-18:/scratch/jjyeung/repo_distill_push`).
- All GCS commands MUST use `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
- NEVER pipe `2>&1` into `zstd` or `tar`. Verify every tar with `zstd -dc | tar -tf -` AND re-download `sha256sum -c`.

## Exact Fixes Required

### 1. Area 1 — `/scratch/jjyeung/repo_distill_push/spatial_v2/eval_7bench_qa.py` (+ `tests/test_stage3_eval.py`)
1. **P0 — Nested / repeated `<answer>` tag parsing in `_answer_segment` (`eval_7bench_qa.py:227, 241-248`):**
   - When `_TAG_RE` matches (e.g. `"<answer><answer>B</answer>"` or `"<answer>Preamble <answer>C</answer>"`), extract the **innermost** last `<(?:MCQ_)?answer>...</(?:MCQ_)?answer>` payload (e.g. `seg = re.split(r"<(?:MCQ_)?answer>", m[-1], flags=re.IGNORECASE)[-1].strip()` or innermost non-nested regex), so `parse_mcq_letter("<answer><answer>B</answer>") == "B"` and `parse_mcq_letter("<answer>Preamble <answer>C</answer>") == "C"`!
   - When `_TAG_RE` finds no closed tag (unclosed prefill output), strip any leading repeated `<(?:MCQ_)?answer>` tags (`re.sub(r"^(?:<(?:MCQ_)?answer>\s*)+", "", t, flags=re.IGNORECASE)`) AND strip a trailing partial closing tag cut off mid-tag at end-of-string (P1-1: e.g. `re.sub(r"</(?:MCQ_)?a(?:n(?:s(?:w(?:e(?:r)?)?)?)?)?$", "", t, flags=re.IGNORECASE)` or matching `</`, `</a`, ..., `</answer` / `</MCQ_answer` prefix without `>`) so `"<answer>B</ans"` parses as `"B"`!
   - Double-check that `"<answer>Based on the images..."` still returns `None` for MCQ and non-prefill untagged text is unchanged.
2. **P1-3 — CLI guard, `stop_strings` receipt flag, EOS-on-last-token truncation, bundle `max_new_tokens`:**
   - `_validate_model_args`: fail closed (raise `ValueError` / `SystemExit`) if `--hf-prefill-answer` is passed with `--bundle-dir` (not HF mode).
   - `HFBaselineAdapter`: track `self.stop_strings_fallback_count` (or `stop_strings_used` flag) so `except TypeError:` is explicitly visible in `generation_settings()` / receipt rather than silent.
   - `ZeroToolAdapter.generate`: respect `out.get("finished")` if present (if `out.get("finished") is True`, `truncated = False`; else `n_new >= max_new_tokens`), and include `max_new_tokens` in bundle `generation_settings()` / shard receipt.
   - In `HFBaselineAdapter.generate` (non-prefill path): if `tok.eos_token_id` is an int or list/set of ints and the last generated token `int(new_ids[-1])` is an EOS token, `truncated = False` even when `n_new == max_new_tokens`!

### 2. Area 2 — `/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/`
1. `libero_policy_worker.py:76`: tighten `"metric" in n.lower()` to `"da3_metric" in n.lower()` (matching `eval_7bench_qa.py:631` and `train_stage2.py:540`).
2. `libero_policy_worker.py:114-128`: fail fast immediately (raise / return error) if `not ckpt["single_checkpoint_verified"]` BEFORE spending ~30s loading the 43 GB model.
3. `orchard_vla_libero_s2_launch.sh`:
   - Line 445: guard empty `st/gl` file (`ORCH_GL_DEFAULT="${ORCH_GL_DEFAULT:-egl}"` after `tr -d '[:space:]'`).
   - Run the `e_lb` import preflight BEFORE the 43 GB `EVAL_ONLY_BUNDLE_GCS` download so env issues fail in 5 seconds instead of after 43 GB download.
   - Guard `gcloud storage cp -r "${EVAL_DIR}" "${GCS_OUT_PREFIX}/"` (strip trailing `/eval` or upload contents into `${GCS_OUT_PREFIX%/}/eval/` cleanly so it can never double-nest `eval/eval/`).

### 3. Area 3 — `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`
1. `spatial_v2_nav_bridge.py`: inside `stamp_export_metadata()`, self-verify that zero keys containing `"da3_metric"` exist in the safetensors header it already reads (raise `RuntimeError` if any are present) before writing `"da3_metric_exported": False`.
2. `orchard_nav_s2_launch.sh`: validate `FREEZE_QWEN_VISION` is strictly `0` or `1` (fail closed otherwise).

### 4. Tests, Tarball Repacks & Receipt
1. Add targeted unit tests covering EVERY fix above (double `<answer><answer>B</answer>`, `<answer>Preamble <answer>C</answer>`, truncated `<answer>B</ans`, `--hf-prefill-answer` + `--bundle-dir` CLI fail-closed, `da3_metric` vs `geometric` key check + fail-fast before load in `libero_policy_worker.py`, `stamp_export_metadata` self-verification, `FREEZE_QWEN_VISION=true` fail-closed).
2. Run ALL test suites (`test_stage3_eval.py`, `test_stage3_core.py`, `test_vla_libero_s2.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py` + `bash -n` on launchers) in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0) on `trinity-2-28` (CPU-only).
3. Repack, upload, and verify (`zstd -dc | tar -tf -` + re-download `sha256sum -c`) all 3 canonical GCS tars (preserving previous as `.prev_audit3`):
   - `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst` (NOTE: `JOB 177423` is already past staging; confirm `177423` has been running > 6 min before uploading)
   - `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst`
   - `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst`
4. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_neon_audit3.md` with exact edits, dual-env test counts, and all 3 verified sha256s.
