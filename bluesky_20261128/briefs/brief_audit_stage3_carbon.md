# Lane: `spatial_v2_v11/audit_stage3_carbon` — Independent Different-Agent Read-Only Cross-Check of Stage-3 Core, G3 Gate & 7-Bench Eval

## Mandate (Strictly Read-Only, Source-Backed Only)
Two Opus workers just built Stage-3 QA SFT core (`config.py`, `native_slots.py`, `stage2_model.py`, `stage3_data.py`, `train_stage3.py`, `orchard_stage3_launch.sh`, `tests/test_stage3_core.py`) and Stage-3 eval (`eval_g3_gate.py`, `eval_7bench_qa.py`, `orchard_eval_qa_launch.sh`, `tests/test_stage3_eval.py`) in `/scratch/jjyeung/orch_home_distill/spatial_v2/`.
Perform an independent hostile read-only audit before we pack `spatial_v2_code_s3_v11.tar.zst` and launch Stage-3 on Orchard `4x H100` (`torch==2.6.0+cu124`, `transformers==5.3.0`).

## Exact Checklist to Audit
1. **Zero Gold / `gt_solver` / `<tool_obs>` Leakage (`stage3_data.py`, `stage2_model.py`, `train_stage3.py`, `eval_g3_gate.py`, `eval_7bench_qa.py`):**
   - Confirm `AuxSlotReadout` targets from E05 `gt_solver` are used ONLY as loss targets, NEVER fed into model inputs, embeddings, queries, or slot conditioning.
   - Confirm `E05 v2` inputs/labels strip/forbid `<tool_obs>` and preserve fail-closed `allow_full_prompt_slots=False` default during packed `[prompt | gold]` training/eval.
   - Confirm `WholeVisMask25` is strictly `0.0` during eval and `generate_zero_tool()`.
2. **Real Integration Between `eval_7bench_qa.py` / `eval_g3_gate.py` and `stage3_data.py` / `stage2_model.py`:**
   - Trace the exact call chain: `eval_7bench_qa.py` -> `ZeroToolAdapter` -> `build_zero_tool_eval_inputs(...)` -> `model.generate_zero_tool(...)` -> `texts` / `raw_texts` -> `score_prediction(...)`.
   - Flag ANY key mismatch, missing tensor dim, device/dtype mismatch, batching assumption, `slot_shuffle_seed` mismatch, or image/video loading crash when run on REAL `vsi5130`/`revsi999`/`vsti450`/`dsi`/`dev_twins` items!
3. **Orchard `4x H100` `torch==2.6.0` + `transformers==5.3.0` & FSDP2 Safety (`train_stage3.py`, `stage2_model.py`, `orchard_stage3_launch.sh`, `orchard_eval_qa_launch.sh`):**
   - Check staggered 4-rank Stage-2 bundle loading (`dist.barrier` ordering, deadlock risk, CPU RAM peak).
   - Check `AuxSlotReadout` under FSDP2 (`fully_shard`, FP32/BF16 dtype, `requires_grad`, warm-loading Stage-2 bundle where `aux_slot_readout` keys don't exist yet -> strict-minus-new-aux-head check, export & reload!).
   - Check `generate_zero_tool()` KV caching with `transformers==5.3.0` (`DynamicCache`/`Qwen3_5DynamicCache`, `cache_position`, `position_ids` MRoPE on decode steps `t >= 1`, GatedDeltaNet recurrent state during cached decode!! — **CRITICAL: verify whether Qwen3.5's hybrid GatedDeltaNet + attention cache works properly step-by-step in `generate_zero_tool()` under `transformers==5.3.0`!**).
   - Check `orchard_stage3_launch.sh` and `orchard_eval_qa_launch.sh` `#SBATCH` flags (no `--gres=gpu:4` conflict with `--gpus-per-node=4`, `EXCLUDE_SCENES`/env quoting, `/tmp` staging `>= 300 GiB`, exact GCS URIs, fail-closed uploads without `|| true`, `da3_deps.tar.zst` + `da3_src.tar.zst` on `PYTHONPATH`, pinned `e_sv` Python).
4. **Scientific Integrity of `slot_intervention_mode="shuffle"` & `AuxSlotReadout`:**
   - Check the 8-channel-group slot permutation in `stage2_model.py`: does it genuinely test slot-dependent reasoning (without breaking normalization/magnitude statistics trivially or acting like random Gaussian noise)?
   - Check Stage-3 training mixture & LR defaults in `train_stage3.py` / `orchard_stage3_launch.sh` (`--freeze-qwen-vision`, frozen base ViT SHA-256 check, geometry/grounding replay fraction so Stage-2 geometry doesn't regress!).

## Output Format
Start with **Verdict:** ONE of `ADMIT_STAGE3`, `ADMIT_STAGE3_WITH_MINOR_FIXES`, or `HOLD`, followed by:
1. Findings table (`P0` / `P1` / `P2`, exact `file:line`, concrete failure mode — zero fluff).
2. Crisp verification of `generate_zero_tool()` hybrid GatedDeltaNet + MRoPE KV cache behavior on `transformers 5.3.0`.
3. Top concrete fixes needed (if any) before launching Stage-3 on Orchard `4x H100`.
Write your full report in <= 120 lines (we will save it to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_stage3_carbon.md`). NEVER edit code or run git.
