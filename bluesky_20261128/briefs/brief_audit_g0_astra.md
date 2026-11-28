# Task: Independent Hostile Audit of `Spatial-V2` `G0` Unified End-to-End Codebase (`spatial_v2/`)

**Mode:** Read-only hostile code review (Codex `gpt-6-astra` high). Do NOT modify any files.
**Scope:** Audit the `G0 = PASS` codebase in `/scratch/jjyeung/orch_home_distill/spatial_v2/` and its receipts in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/build_g0_unified_base.md` and `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/`.

## Audit Focus (Report ONLY Verified Bugs, Scientific Validity Flaws, Silent Fallbacks, or `Stage-1B`/`Stage-2` Footguns)
Check these exact files line-by-line:
1. `spatial_v2/arm_c_loader.py` — Key mapping, `output_conv2_aux` allowlist, RoPE coordinate calibration, `_causal_global_step` streaming/prefix causality, `da3_metric` removal at export/deploy.
2. `spatial_v2/native_depth.py` — `NativeMetricDepthHead` (`z0` parameterization, numerical stability in BF16/fp32, `z_K` single focal scaling — check for any double focal multiplication, sign errors on mirrored `f_x`, `ScaleAnchor` weighting, `SE(3)` residual composition & gravity leveling).
3. `spatial_v2/native_slots.py` — `GeoControlSlots` (`K=32`), differentiable `grid_sample` coordinate convention (`align_corners`, `[u,v]` vs `[y,x]`, mirror consistency), causal streaming state updates, `GatedSlotCrossAttention` zero-init gate & gradient flow.
4. `spatial_v2/vla_expert.py` & `spatial_v2/stage2_model.py` — Explicit `Qwen3_5TextModel` layer loop (check RoPE/attention mask/cache/GatedDeltaNet arguments vs upstream `transformers` `Qwen3_5TextModel.forward`!), `48`-tensor `fp32` protection across `.bfloat16()` / FSDP2 / ZeRO-3 / `load_state_dict`, `action_loss`-only gradient flow, zero `detach()` leaks, single-checkpoint deployability (`requires_teacher_files=false`).
5. `spatial_v2/stage2_data.py` & `spatial_v2/train_stage2.py` & `spatial_v2/fast_eval.py` — Exact join verification, physical privileged-token stripping (can ANY leak sneak through JSON/dict/prompt fields?), gauge-twin transforms (`mirror` signed-`f_x`, `reversal`, `reference_change` pose/flow/gravity transformation laws), FSDP2/consolidated export completeness (`864` tensors on tiny — check real 9.6B export & reload!), and `fast_eval.py` loading trained native heads.
6. `spatial_v2/tests/test_g0_admission.py` — Are any tests vacuous, testing tiny/mock paths where real 9.6B / FSDP2 would silently break?

## Output Format
Classify every verified finding strictly by severity:
- **P0 (Must-Fix Before Stage-2 4×H100 Launch):** Exact `file:line`, minimal reproduction mechanism, and exact failure consequence.
- **P1 (Must-Fix Before Stage-1B / Stage-3 / Eval Claims):** Exact `file:line` and concrete consequence.
- **P2 (Cleanup / Performance):** Exact `file:line`.
End with a clear **Verdict (`ADMIT_STAGE1B` / `ADMIT_STAGE2_AFTER_P0` / `HOLD`)** and exact checklist of P0/P1 fixes. Do NOT design broad refactors; keep every point razor-sharp and verified against actual code lines.
