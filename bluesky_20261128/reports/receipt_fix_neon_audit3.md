# Receipt: Neon Audit #3 remediation (P0 + P1s, `spatial_v2`, `work_vla_libero_s2`, `work_nav_e2e_vla`), 2026-11-29

**Verdict:** the P0 and every P1 listed in the brief are fixed. Tests pass **151/151 in `p1cpu`** (transformers 5.12.1) and **151/151 in `tf530`** (transformers 5.3.0) on trinity-2-28, CPU only, and `bash -n` passes on all 4 launchers. The 3 canonical code tars were rebuilt, uploaded and verified, and each previous object is kept as `.prev_audit3`. No Git, Slurm, GPU or deletion.

Edits are in `trinity-2-18:/scratch/jjyeung/repo_distill_push`. The 8 edited files are md5-identical in the 2-28 test tree (`/scratch/jjyeung/fix_neon_audit3_20261129/md5_2_{18,28}.txt`).

## 1. Area 1: `spatial_v2/eval_7bench_qa.py`
- **P0, nested or repeated `<answer>` tags (`_answer_segment`):**
  - With a closed tag, the parser cuts the last `_TAG_RE` match after its innermost opening tag (`_OPEN_TAG_RE.split(m[-1])[-1]`).
    - `parse_mcq_letter("<answer><answer>B</answer>") == "B"`
    - `parse_mcq_letter("<answer>Preamble <answer>C</answer>") == "C"`
    - `parse_number` and `parse_label` gain the same fix.
  - With no closed tag, output that starts with an opening tag (prefill stopped by EOS or the cap) drops all leading repeated openers and keeps the text after the last opener.
    - `<answer><answer>B` gives `B`, and `<answer>Preamble <answer>C` gives `C`.
- **P1-1, closing tag cut at the token cap:** new `_strip_partial_close_tag` removes any proper prefix of `</answer>` or `</MCQ_answer>` at the end of the string (`<`, `</`, `</ans`, `</answer`, `</MCQ_a`, …), case-insensitive.
  - `<answer>B</ans` gives `B`, and `<answer>1.5</answ` gives `1.5`.
  - This applies only to text that starts with an opening tag. Untagged text is returned unchanged (`"plain B</ans"`, `"x < y"`).
  - `<answer>Based on the images...` still returns `None`.
- **P1-3, telemetry and CLI:**
  - **CLI guard:** `_validate_model_args` now raises `ValueError` when `--hf-prefill-answer` is passed without `--hf-baseline-dir` (that is, with `--bundle-dir`). `--no-hf-prefill-answer` is still accepted.
  - **`stop_strings` fallback is now visible:**
    - `HFBaselineAdapter` counts `stop_strings_requested_count` and `stop_strings_fallback_count`.
    - The first `TypeError` fallback prints a stderr warning.
    - Shard receipts get `hf_stop_strings = {stop_strings, requested_count, fallback_count, stop_strings_used}`.
    - The merged receipt sums these across shards (`_merge_stop_strings`).
    - The static `hf_generation` also records `stop_strings`. The dynamic counts stay outside `hf_generation` so the cross-shard settings-equality check still holds.
  - **EOS on the last token (HF, both prefill and free-form):** if the last generated id is an EOS id, the row is `truncated=False` even when `n_new == max_new_tokens`.
    - EOS ids are the union of `tok.eos_token_id` and `model.generation_config.eos_token_id`, each an int or list of ints. Non-int values, including bools, are ignored.
  - **`ZeroToolAdapter`:**
    - A `finished` flag that is true (bool, tensor, array or list, row 0) gives `truncated=False`. Otherwise the rule stays `n_new >= max_new_tokens`.
    - New `generation_settings()` returns `max_new_tokens`, `temperature=0`, greedy decoding and the truncation rule. It is written as `bundle_generation` in bundle shard receipts and in the merged receipt.
    - Merge now fails closed when bundle shards report different `bundle_generation`.

## 2. Area 2: `work_vla_libero_s2/`
- `libero_policy_worker.py`:
  - The metric-key check is now `"da3_metric" in n.lower()`. Names like `geometric`, `symmetric` and `metric_scale` no longer count.
  - `main()` runs `verify_single_checkpoint_bundle` first. If the bundle is not verified, it raises `RuntimeError("single checkpoint not verified …")` before importing numpy, torch or `eval_spatial_v2_libero`, and before building `SpatialV2LiberoPolicy`. That is, it fails before the 43 GB load.
  - The client receives `ready:false` plus the error, and the worker exits with code 2.
- `orchard_vla_libero_s2_launch.sh`:
  - **New section 2c** (after the e_sv preflight, before section 3):
    - `orch_gl_default()` reads `st/gl` with `tr -d '[:space:]'`, then falls back to `egl`.
    - It sets up `EVAL_HOME`, `SPLIT_EVAL_ENV`, `KIT_SHIMS` and `EVAL_CLIENT_PYTHONPATH`.
    - `eval_client_preflight()` runs once and is idempotent. It runs in a subshell with the same GL, osmesa, mesa-cache, `PYTHONNOUSERSITE` and HOME environment the cells use.
  - With `EVAL_ONLY=1`, the e_lb preflight now runs **before** the 43 GB `EVAL_ONLY_BUNDLE_GCS` pull. Training runs call it in section 8, as before.
  - Section 8 sets `ORCH_GL_DEFAULT="$(orch_gl_default)"; ORCH_GL_DEFAULT="${ORCH_GL_DEFAULT:-egl}"`.
  - **Eval upload:**
    - Destination: `GCS_EVAL_URI="${GCS_OUT_PREFIX%/}"`, then `"${GCS_EVAL_URI%/eval}/eval"`.
    - The launcher fails closed if `eval_summary.json` is missing.
    - It runs `gcloud storage cp -r "${EVAL_DIR}"/* "${GCS_EVAL_URI}/"`, then `ls` verifies `${GCS_EVAL_URI}/eval_summary.json`.
    - The default layout is unchanged (`<prefix>/eval/eval_summary.json`). A prefix that ends in `/eval` or `/eval/` can no longer produce `eval/eval/`.

## 3. Area 3: `work_nav_e2e_vla/`
- `spatial_v2_nav_bridge.py`:
  - New `safetensors_tensor_names()` reads only the header.
  - `stamp_export_metadata()` raises `RuntimeError` if any weight key contains `da3_metric` (case-insensitive). The check runs before anything is written, so a failing bundle's `model_config.json` is untouched.
- `orchard_nav_s2_launch.sh`: `case "${FREEZE_QWEN_VISION}" in 0|1) ;; *) FATAL … exit 2 ;; esac` runs right after the default is set, before any staging.

## 4. Tests (trinity-2-28, `CUDA_VISIBLE_DEVICES=""`, torch 2.11.0+cpu, tree `/scratch/jjyeung/fix_neon_audit3_20261129/tree`)
| suite | p1cpu (5.12.1) | tf530 (5.3.0) |
|---|---|---|
| `test_stage3_eval.py` + `test_stage3_core.py` + `test_vla_libero_s2.py` | 129 passed | 129 passed |
| `test_nav_s2_bridge.py` + `test_nav_qwen35_fsdp2.py` (`work_nav_e2e_vla` on `PYTHONPATH`) | 22 passed | 22 passed |
| `bash -n` on `orchard_eval_qa_launch.sh`, `orchard_vla_libero_s2_launch.sh`, `orchard_nav_s2_launch.sh`, `orchard_train_nav_vla.sh` | rc 0 ×4 | |

Logs are in `2-28:/scratch/jjyeung/fix_neon_audit3_20261129/run3/{p1cpu,tf530,bash_n}.log`. The run3 numbers are the final result. Two earlier runs failed, and both failures were test-harness problems:
- **run1:** both nav files failed collection with `ModuleNotFoundError: nav_dataset`, because `work_nav_e2e_vla/__init__.py` stops pytest from putting that directory on `sys.path`. Fix: the nav tests now run in their own invocation with `work_nav_e2e_vla` on `PYTHONPATH`.
- **run2:** one new test used a tmp dir named `e[2,99]`, and its comma split the media-root path. Fix: the dirs are now named by index.

New tests:
- **`test_stage3_eval.py`:**
  - `test_repeated_answer_tags_parse_innermost_last_payload`
  - `test_cut_closing_tag_at_token_cap_parses`: 13 cut forms, prose still `None`, untagged text unchanged.
  - `test_hf_prefill_answer_with_bundle_dir_fails_closed`
  - `test_hf_stop_strings_fallback_is_counted_in_receipt`
  - `test_hf_eos_on_last_token_is_not_truncation`: int, list and tuple EOS; generation_config EOS; non-EOS last token still truncated.
  - `test_zero_tool_adapter_respects_finished_and_reports_max_new_tokens`
  - `test_bundle_shard_and_merged_receipts_record_bundle_generation`: includes the mismatched-settings merge failure.
  - `test_hf_prefill_answer_cmd_run_merge_receipts` now checks merged `hf_stop_strings`.
  - The tiny-Qwen3.5 real-generate test now accounts for EOS on the last token and checks `stop_strings_used=True`.
- **`test_vla_libero_s2.py`:**
  - `test_libero_policy_worker_da3_metric_key_match_and_fail_fast_before_model_load`: `geometric`, `symmetric` and `metric_scale` pass; `DA3_METRIC` fails; unverified and missing bundles exit 2 and `SpatialV2LiberoPolicy` is never built.
  - `test_orchard_launcher_client_preflight_before_bundle_pull_gl_default_and_single_eval_prefix`:
    - A broken e_lb fails with no bundle pull.
    - In a shared log, the preflight appears once and before the pull.
    - Empty or whitespace `st/gl` gives `egl`, and `osmesa\n` gives `osmesa`.
    - The prefixes `…/eval/`, `…/eval` and `…/` all produce a single `eval/`.
  - The fake `gcloud cp` now accepts multiple sources.
- **`test_nav_s2_bridge.py`:** `test_stamp_export_metadata_refuses_da3_metric_tensors_and_launcher_freeze_flag_fails_closed`. A clean bundle stamps. Two `da3_metric` keys raise, and the config is not written. `FREEZE_QWEN_VISION` values `true`, `yes`, `2`, ` 1` and `on` each exit 2.

## 5. Code tars (repacked from the current GCS object, same member list and order, only this lane's files refreshed)
JOB 177423 was `RUNNING` at 00:30:34 elapsed (poll at 22:57Z) before the upload, so it was well past staging.

| GCS object | new sha256 | bytes | members (refreshed) | previous kept as `.prev_audit3` (+ `.sha256.prev_audit3`) |
|---|---|---|---|---|
| `gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst` | `159e269ea92bfb5940f50d97210cb3a9f966d334e0dfffce0a9dd7912324ef0b` | 425,786 | 54 (`eval_7bench_qa.py`, `tests/test_stage3_eval.py`) | `ab9ea54bde49b587aa69fc320dfbe0cdf74353adaaaa8cc80641fa4318d765ad` |
| `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst` | `2f1098cc64ee21399f6cfbcf09005c8a6b81e720d38fbb01b87731c38e68d676` | 73,538 | 7 (`libero_policy_worker.py`, launcher, test) | `156de8ad189495ce4074b7b4ab566b6fce002f300c1111991fd2248cd027e5e9` |
| `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` | `cb4a8b7867bd7cfb7386d5a13992cc5c66334e03eef0937cf0429168117e8b73` | 96,671 | 22 (`spatial_v2_nav_bridge.py`, launcher, test) | `1727f5fc81b2fd35e95e61630f5bbba0b1d75ec8bf7c463184c2c725149883d5` |

- Before each upload, the script re-hashed the live GCS object to confirm it was still the repack base. It also confirmed that no `.prev_audit3` object already existed.
- Apart from the refreshed files, no tar member differs from the working tree (`tars/repack_report.json`).
- Checks per tar:
  - Local build: `zstd -dc | tar -tf -` returned rc 0/0, the extracted files byte-match the repo (50, 7 and 20 files, 0 diffs), and `sha256sum -c` passed.
  - After re-downloading from GCS: `sha256sum -c` passed on the GCS `.sha256` sidecar, `zstd -dc | tar -tf -` returned rc 0/0, and `cmp` against the local build matched.
- No `2>&1` was piped into `zstd` or `tar`. All GCS calls went through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
- Work files: `/scratch/jjyeung/fix_neon_audit3_20261129/{scripts/repack.py,scripts/run_tests_2_28*.sh,tars/{cur,new,xcheck,verify},tars/upload.log}`.

## 6. Not changed
- The P1 about the Qwen3.5 BPE boundary (whether `>` attaches to the next letter after a prefilled `<answer>`) needs tokenization checked on the target snapshot. The brief did not ask for that, so no code change was made. The P0 parser fix covers the repeated-`<answer>` symptom it can cause.
