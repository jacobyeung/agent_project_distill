# Independent Read-Only Verification of `G0-v3` Remediation (`spatial_v2/`)

You are running an independent, strictly read-only verification pass over `G0-v3` against the prior `HOLD` findings in:
- Prior audit (`HOLD`): `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_g0_v2_astra.md`
- `G0-v3` remediation report: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/remediation_g0_v3.md`
- 2-rank FSDP2 + real `E05 v2_s3` CPU receipt: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v3_cpu_fsdp2_e05_receipt.json`
- Real `10.82B` GPU-7 FSDP2 + real `E05 v2_s3` + isolated subprocess receipt: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v3_gpu7_fsdp2_receipt.json`
- Source & tests: `/scratch/jjyeung/orch_home_distill/spatial_v2/` (especially `arm_c_loader.py`, `native_depth.py`, `native_slots.py`, `geo_heads.py`, `stage2_data.py`, `stage2_model.py`, `train_stage2.py`, `fast_eval.py`, `orchard_stage2_launch.sh`, `tests/test_g0_admission.py`).

## Mandate (Read-Only, Zero Rubber-Stamping)
1. Verify EVERY one of the 5 launch blockers, ALL 4-rank FSDP2 hazards (collective-order invariance, `conv1d` unsharding under `causal_conv1d_fn`, FP32 master weights at `lr=1e-5`, single-seed init, cross-rank loss reduction, launcher data staging & bundle export), AND EVERY previously `PARTIAL`/`STILL_OPEN` item (`P0.2, P0.4, P0.5, P0.6, P0.7, P0.8, P1.1–P1.5, P1.7, P1.9, P1.10`) directly in the source code and tests.
2. Check for ANY subtle regressions introduced by `G0-v3` edits (especially around `arm_c_loader.py` uniform-batch masking, `stage2_model.py` FP32-master FSDP2 grouping, `stage2_data.py` zero-tool E05 encoding & `<think>` stripping, and `orchard_stage2_launch.sh`).
3. Output a concise, decisive report starting with **Verdict:** `ADMIT_STAGE2`, `ADMIT_STAGE2_WITH_MINOR_FIXES`, or `HOLD`, followed by a compact closure table and any verified residual issues (`file:line` + minimal repro).
