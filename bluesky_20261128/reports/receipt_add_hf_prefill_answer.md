# Receipt: `--hf-prefill-answer` / `HF_PREFILL_ANSWER` + truncation telemetry (2026-11-29)

No Git, no deletions, no GCS writes, no Orchard submissions, no GPU use (tests on trinity-2-28 used `CUDA_VISIBLE_DEVICES=""`).

## Edited files (`/scratch/jjyeung/repo_distill_push/spatial_v2/`)
Pre-edit copies: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/orig_pre_prefill/`. These copies are byte-identical to the members of the current GCS tar (sha `8a0e72fd…`).

1. `eval_7bench_qa.py`
   - New CLI flag `--hf-prefill-answer` / `--no-hf-prefill-answer` (`BooleanOptionalAction`, default False).
   - `HFBaselineAdapter(prefill_answer=False)`:
     - `generation_settings()` logs `hf_prefill_answer`.
     - `render_chat` appends `<answer>` after the template, in both `nothink` and `strip` modes.
     - `generate` passes `stop_strings=["</answer>"]` and `tokenizer=tok`. On `TypeError` it calls `generate` once more without them.
     - `generate` returns `text = "<answer>" + decoded_new`.
     - Truncation: `truncated=False` when `</answer>` (case-insensitive) appears in `decoded_new`; otherwise `truncated = n_new >= max_new_tokens`. With prefill off, the code path is unchanged.
   - `_answer_segment`: when no closed tag is found, it strips one leading unclosed `<answer>`/`<MCQ_answer>`. On untagged text the result is the same as before.
   - `_resolve_max_new_tokens`: an explicit value wins; otherwise HF with prefill → 32, HF → 128, bundle → 32.
   - `output_health` (overall and per benchmark), shard receipts and `merged_receipt.json` gain `non_truncated_count` and `truncation_rate`. The shard and merged top levels also gain `truncation_unknown_count`. `truncation_rate` = truncated / (truncated + non-truncated), or `None` when no row reports a token count. Every existing key is kept.
2. `orchard_eval_qa_launch.sh`
   - New env `HF_PREFILL_ANSWER="${HF_PREFILL_ANSWER:-0}"`.
   - In HF modes:
     - `1` passes `--hf-prefill-answer`, and `MAX_NEW_TOKENS` defaults to 32.
     - `0` passes `--no-hf-prefill-answer`, and the default stays 128.
     - Any other value fails closed.
   - Bundle mode with `HF_PREFILL_ANSWER≠0` fails closed.
   - After the guards, a new banner line logs `Config: model_mode=… hf_prefill_answer=… max_new_tokens=…`. The HF-mode log line also includes `hf_prefill_answer=`.
3. `tests/test_stage3_eval.py`
   - Seven new tests:
     - render and settings for both think modes;
     - `generate` with stop_strings and tokenizer, the TypeError fallback, the prefix, and the truncation rules (a close at `n_new == cap` is not truncated; the cap without a close is);
     - parser cases (`<answer>B</answer>`, `<answer>B`, `<answer>1.5`, CoT ending in `<answer>C</answer>`, and `<answer>Based on the images…` → `None`);
     - `_resolve_max_new_tokens` defaults and overrides;
     - prefill `cmd_run` + merge receipts;
     - sandboxed launcher runs (bundle+prefill fails closed; HF+prefill logs 32; an explicit 64 wins; `0` logs 128; `yes` is rejected);
     - a real tiny Qwen3.5 `generate` that accepts `stop_strings` and `tokenizer` without falling back.
   - The existing exact-dict `output_health` assertion now includes the two new keys.

`stage3_data.py`: not touched (see the audit below).

## Tests (trinity-2-28, CPU only, run from the extracted new tar)
`test_stage3_eval.py` + `test_stage3_core.py`:
- p1cpu (transformers 5.12.1): **102 passed, 0 failed, 0 skipped**
- tf530 (transformers 5.3.0): **102 passed, 0 failed, 0 skipped**

Logs: `2-28:/scratch/jjyeung/hf_prefill_20261129/{p1cpu,tf530}.log`.

## Local tar (not uploaded)
- Path: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/spatial_v2_code_s3_v11_prefill.tar.zst`
- Sidecar: `.sha256`
- Size: 422,778 bytes
- sha256: `ab9ea54bde49b587aa69fc320dfbe0cdf74353adaaaa8cc80641fa4318d765ad`
- Build: the current GCS tar (sha `8a0e72fd…`) with only the 3 edited files replaced. It has the same 54 members in the same order (`cmp` of the two member lists is identical).
- Checks: `zstd -dc | tar -tf -` returned rc 0/0, `sha256sum -c` passed, and the extracted files byte-match the repo.
- Upload (orchestrator, after `177412` is past staging): copy it to `stage2_data_v1/spatial_v2_code_s3_v11.tar.zst` with a `.sha256` sidecar whose filename field is the GCS name.

## egoexo4d_2ab timestamp audit (Carbon audit #2 note)
- Measured on the 5-camera × 6-time test fixture with 16 views. `frame_indices` are monotonic `[0,1,5,…,29]`.
- `timestamps` are a sawtooth per camera: seconds `[58.2, 69.8, 116.2, 58.2, …]`, anchor_norm `[0, .2, 1, 0, …]`.
- The `Views (1-indexed): [1: aria03@00:58.2, …]` header is correct.
- Verdict: no clean fix is needed, and none was made.
  - The sawtooth values are true synchronized capture times, so views from different cameras at the same moment share a time.
  - Forcing them monotonic would claim, falsely, that cam02's view comes after cam01's view at the same instant.
  - Only the sealed bundle reads `timestamps`; the HF baseline gets images and the prompt only.
  - The bundle's causal ordering check fires only for streaming with `prev_state`, which zero-tool one-shot eval never uses.
  - The open cost is that bundle results on egoexo4d_2ab see a multi-camera time pattern unlike training. Changing that would be a protocol decision (e.g. per-camera view ids), not a bug fix.

## Stage scratch (kept; listed for later cleanup)
`stage/{ref_x,new_x,chk_x,orig_pre_prefill}`, `stage/{ref,new}_members.txt`, `stage/egoexo_ts_audit.py`, `stage/run_tests_2_28.sh`, and `2-28:/scratch/jjyeung/hf_prefill_20261129/`.
