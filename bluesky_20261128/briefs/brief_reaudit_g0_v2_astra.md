# Read-Only Hostile Re-Audit of `G0-v2` Remediation (`spatial_v2/`)

You are performing a **strict, independent, read-only hostile re-audit** of the `G0-v2` remediation against the prior `HOLD` verdict in:
- Prior audit: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_g0_astra.md`
- Remediation report: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/remediation_g0_v2.md`
- Real `10.7B` GPU-5 FSDP2/BF16 receipt: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v2_gpu5_fsdp2_receipt.json`
- GPU-5 receipt script: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/run_g0_v2_gpu5_fsdp2_receipt.py`
- Source code & tests: `/scratch/jjyeung/orch_home_distill/spatial_v2/` (specifically `arm_c_loader.py`, `native_depth.py`, `native_slots.py`, `vla_expert.py`, `stage2_data.py`, `stage2_model.py`, `train_stage2.py`, `fast_eval.py`, `tests/test_g0_admission.py`, and `orchard_stage2_launch.sh`).

## Your Mandate (Read-Only, Zero Rubber-Stamping)
1. **Verify every single `P0.1–P0.8` and `P1.1–P1.10` closure claim directly in the source code and tests** — NEVER take `remediation_g0_v2.md` on trust! Check exact line numbers, edge cases, and whether each regression test in `tests/test_g0_admission.py` is truly non-vacuous.
2. **Hunt specifically for subtle residual blockers before `4× H100` Stage-2 launch:**
   - **Multi-rank (`world_size=4`) FSDP2 hazards:** Does `apply_fsdp2_mixed_precision` (`cast_forward_inputs=False`), `get_model_state_dict`, `GradScaler`/AdamW, or `train_stage2.py` have ANY bug that passes on `world_size=1` (`GPU 5`) but will crash or corrupt weights on `4× H100` (`world_size=4`)? Check `orchard_stage2_launch.sh` too!
   - **P0.5 gold-answer leakage edge cases:** Can ANY gold answer token still leak into `GeoControlSlots` under prompt/answer packing, `prompt_attention_mask=None`, multi-turn conversations, or missing `labels`?
   - **P0.4 FP32 protection edge cases:** Are ALL `GatedDeltaNet` sensitive params + rotary buffers truly FP32 across load, FSDP2 `all_gather`, optimizer step, export, and cold reload? Does `cast_forward_inputs=False` cause any BF16/FP32 matmul mismatch anywhere in `Qwen3.5` vision/text layers?
   - **P0.6 / P0.7 data integrity:** Can any real `E05 v2` schema field (`e05_api_factory/runs/v2_s3/`) fail to join unexpectedly OR leak privileged tokens?
   - **P0.8 bundle portability:** Is `g0_v2_gpu5_bundle/model_config.json` truly free of Trinity paths and self-contained for offline cold reload on Orchard?
   - **P1.1–P1.10 math/contract soundness:** Check streaming causality (`lora16` + `ScaleAnchor` + carried state), unified canonical frame (`rot`/`trans`/`gravity`/`log_depth`), `GaugeTwin` alignment, `FlowExpert` train/infer parity, and `RΣRᵀ` robot-frame covariance.
3. **Do NOT design new architecture features** — report ONLY verified bugs, legality/leakage issues, scientific-validity errors, or `4× H100` executability hazards, with exact `file:line` citations!

## Output Format
Produce a crisp, decisive audit report starting with:
- **Verdict:** ONE of `ADMIT_STAGE2`, `ADMIT_STAGE2_WITH_MINOR_FIXES`, or `HOLD`.
- **Closure Table:** Status (`CLOSED` / `PARTIAL` / `STILL_OPEN`) for EVERY `P0.1–P0.8` and `P1.1–P1.10` with exact code evidence.
- **Any New / Residual Findings (`P0` / `P1` / `P2`):** Exact `file:line`, failure mechanism, and minimal reproduction condition.
- **`4× H100` Multi-Rank Readiness Check:** Specific assessment of `train_stage2.py` + `orchard_stage2_launch.sh` for `world_size=4` FSDP2.
