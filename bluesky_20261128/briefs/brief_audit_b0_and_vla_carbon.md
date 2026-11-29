# Independent Read-Only Cross-Check Audit: B0 HF Baseline Adapter (`#39`) + Single-Forward Paired LIBERO VLA (`#34–#38`)

## Role & Scope (Strictly Read-Only — Output Concise Markdown Report to Stdout)
You are an independent hostile reviewer (`gemini-4-carbon`) cross-checking Checkpoints #34–#39. Report ONLY verified P0 (scientific invalidity, crash, silent bias, or corruption) and P1 (material edge case or reproducibility risk) findings with exact `file:line` citations, plus a PASS/CONDITIONAL/FAIL verdict per area. Keep the audit focused and concise (under 120 lines).

## Exact Files to Audit
1. **B0 HF Baseline Adapter & `dev_twins` Eval (`#39`):**
   - `spatial_v2/eval_7bench_qa.py` (focus on `HFBaselineAdapter`, `ImageOnlyVLProcessor`, `load_hf_baseline`, `NoExternalCallsGuard` Triton stack-frame allowlist, `dev_twins` registry, `merge` identity checks — verify whether B0 gets 100% scientifically fair, apple-to-apple identical frames, prompts, parsing, and scoring vs `Spatial-V2`!).
   - `spatial_v2/stage3_data.py` (`select_zero_tool_eval_views`, `load_selected_view_images`, `egoexo4d_2ab` `media.frames` + pinned exo refs).
   - `spatial_v2/orchard_eval_qa_launch.sh` (HF mode guards, `cp -rL` snapshot staging, `dev_twins` `k1_stage2_bundle.tar` extraction without `gt/`, fail-closed bundle mode).
2. **Stage-4a LIBERO Fixes (`#34–#38`):**
   - `work_vla_libero_s2/train_spatial_v2_libero.py` (single stacked `[clean; aug]` forward in `run_paired_vla_microstep` — check for any subtle batch-mixing, mask broadcast, loss scaling, or `vla_valid=False` defect, plus why `optimizer_steps=30` on a 20-step smoke from a 10-step parent!).
   - `work_vla_libero_s2/geo_to_base.py` (`reduce_dtype in (None, torch.float32)` check).
   - `work_vla_libero_s2/libero_contact_dataset.py` (PyAV `_read_mp4_frames` RGB channel ordering & frame indexing vs OpenCV fallback).
   - `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh` (AV1 preflight, `LIBERO_CONFIG_PATH` per cell, fail-closed uploads).

## Output Format
- **Summary Verdict:** `[PASS | CONDITIONAL | FAIL]` per area.
- **P0 Findings:** `file:line`, failure/bias mechanism, exact trigger.
- **P1 Findings:** `file:line`, mechanism, trigger.
- **Verified Clean Checks:** brief bullet list.
