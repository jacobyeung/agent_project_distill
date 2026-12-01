# Independent Read-Only Cross-Check Audit #3 (Checkpoint #42): `--hf-prefill-answer`, Stage-4a `e_lb`/`e_sv` LIBERO Eval Worker, and Stage-4b Nav Metadata

## Scope & Output
Review Checkpoint #42 in `/scratch/jjyeung/repo_distill_push` skeptically and adversarially. Report verified P0 (scientific invalidity, crash, silent bias, protocol break, or corruption) and P1 (material edge case or reproducibility risk) findings with exact `file:line` citations, plus a `PASS` / `CONDITIONAL` / `FAIL` verdict per area. Keep the report concise (under 120 lines).

## Exact Files to Audit (Read Only)
1. **Area 1 — `--hf-prefill-answer` & Truncation Telemetry:**
   - `/scratch/jjyeung/repo_distill_push/spatial_v2/eval_7bench_qa.py` (`_answer_segment`, `HFBaselineAdapter.render_chat`, `HFBaselineAdapter.generate`, `stop_strings=["</answer>"]`, truncation calculation, `_resolve_max_new_tokens`, `output_health` / `merged_receipt.json` schema).
   - `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_eval_qa_launch.sh` (`HF_PREFILL_ANSWER`, `MAX_NEW_TOKENS` defaulting, bundle fail-closed guards).
   - Check specifically: (a) Could `<answer>` prefill introduce tokenization boundary artifacts with Qwen3.5 BPE (e.g. `<answer>` + `A` vs `<answer>A` token merge, or `stop_strings=["</answer>"]` dropping `</answer>` vs including it in `new_ids` so `"</answer>" in decoded_new` is wrong)? (b) Could `_answer_segment` stripping an unclosed `<answer>` mis-parse anything on non-prefill or truncated runs? (c) Is `B0-direct` scientifically fair and apples-to-apples with direct-answer `Spatial-V2`?

2. **Area 2 — Stage-4a LIBERO Split-Env Eval Worker (`e_lb` + `e_sv`) & `EVAL_ONLY_BUNDLE_GCS`:**
   - `/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/libero_policy_worker.py`
   - `/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/eval_spatial_v2_libero.py` (`RemoteSpatialV2LiberoPolicy`, lazy imports, `--plus-camera-ids` fail-closed checks, `--max-tasks`/`--max-episodes-per-task`, multi-cell merge).
   - `/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/orchard_vla_libero_s2_launch.sh` (`EVAL_ONLY_BUNDLE_GCS`, `du -s` byte verification, `e_lb`/`e_sv` `PYTHONPATH` isolation, `MUJOCO_GL`/`fake_home`/`kit/shims`, zero `/project` or `/home` writes, eval GCS upload).
   - Check specifically: (a) Could `gcloud storage du -s` output format mismatch break `EVAL_ONLY_BUNDLE_GCS`? (b) Could `libero_policy_worker.py` deadlock on stdio buffering, leak stdout noise into `IPC_JSON:`, silently load extra weights, or drop `dt=1` velocity / action-chunk parity? (c) Could `e_lb` fail on missing `eval_spatial_v2_libero.py` imports or `torch.cuda.is_available()` returning `False` in `e_lb`?

3. **Area 3 — Stage-4b Nav Metadata Polish:**
   - `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/orchard_nav_s2_launch.sh` (`FREEZE_QWEN_VISION` default)
   - `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/spatial_v2_nav_bridge.py` (`stamp_export_metadata`, `da3_metric_exported`, `weight_storage_dtype`, and verify `_apply_freeze_qwen_vision_preserve_lora` + `top_taps` LoRA attribute casing `lora_a`/`lora_b` vs `stage2_model.py`'s `lora_A`/`lora_B`)
   - `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/train_nav_vla.py` (cold-reload receipt fields).
