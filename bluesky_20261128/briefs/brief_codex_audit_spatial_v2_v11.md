# Independent Read-Only Final Audit (`Spatial-V2 v1.1`) & Post-`B1 10k` HARM Stage-2 Launch Ruling (`GPT-6.2 Astra`)

You are running an independent, strictly read-only hostile audit and Stage-2 launch ruling for **`Spatial-V2 v1.1`** before launching `4× H100` Stage-2 training on Orchard.

## Critical New Empirical Finding (Just Verified on Orchard `4× H100`)
On exact matched `10,000`-step `LIBERO-Spatial d5_s0` (`bs=16, ga=1, global=64, lr=3e-5, ZeRO-3 bf16, freeze_modules: visual`, `seed=17`, `0` NaN, `0` client errors, `876` paired episodes via `compare_arms.py`):
- **`B0` (`base Qwen3.5-9B`, `Job 176727`):** `LIBERO-Spatial:50` = **`436/500` (`87.20%`)**, zero-demo **`LIBERO-Plus +Cam`** = **`313/376` (`83.24%`)**, combined **`85.0%`**.
- **`B1` (`step-544` naive spatial-QA SFT, `Job 176717`):** `LIBERO-Spatial:50` = **`425/500` (`85.00%`, `-2.20 pp`)**, zero-demo **`LIBERO-Plus +Cam`** = **`201/376` (`53.46%`, `-29.79 pp` COLLAPSE!!)**, combined **`71.8%`** (`Δ = -13.2 pp`, 95% CI `[-15.18, -11.30]`, McNemar `p = 1.58e-14` -> **`HARM`**).
- **Simultaneously, our 3 new single-checkpoint differentiable winners ALL passed their gates:**
  1. `Stage-1B-Geom v5` (`da3_metric_exported=False`, strict zero-peek `train_dev`): `Hab90 z_hi` `SI-AbsRel=0.0789` (PASS), `d1=78.51%` (`+10.55 pp` vs `v4`), `leg_err=0.118 m`; `K1-heldout 16v` `fovfix AbsRel=0.1195` (PASS), `d1=87.53%`.
  2. `BS4 #1 CanonicalContactHead` (`r_target = p_target^base - p_gripper^base`, 3 seeds): `-91.7%` pair disc / `-52.3%` `+Cam` / `+27.0 pp` unseen identical-distractor SR / `100%` target-bowl grasping (`-0.20%` params, `+2.98 ms`).
  3. `Arm R2` (`QueryConditionedSE3RelationalSlots` `912K` params + `WholeVisMask25` + `AuxSlotReadout`, 3 seeds `17/42/103`, `8/8` pytest): `both_twins = 78.81%` (`+28.42 pp`, `s42: 85.66%`), `overall = 59.63%` (`+11.06 pp`), `ord = 38.24%` (`+0.75 pp`), `shuf_drop = +20.49 pp` overall / `+33.20 pp` twins (`2–3.3×` `G3`), `corr_flip = 82.57%` (`65.66%` never-trained, `435×` base).

## Artifacts to Inspect Directly
1. Prior audit (`7` residual items): `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_g0_v3_codex.md`
2. Blue-Sky R4 integration blueprint: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/bs4_spatial_v2_v1_codex.md`
3. Core `Spatial-V2 v1.1` source & tests: `/scratch/jjyeung/orch_home_distill/spatial_v2/` (`config.py`, `qwen_vision_features.py`, `micro_grounder.py`, `stream_state.py`, `causal_arm_c.py`, `arm_c_loader.py`, `native_depth.py`, `native_slots.py`, `fast_deltanet.py`, `nav_head.py`, `vla_expert.py`, `stage2_data.py`, `data_k1_local.py`, `stage2_model.py`, `train_stage2.py`, `fast_eval.py`, `orchard_stage2_launch.sh`, `tests/test_g0_admission.py`, `tests/test_spatial_v2_v1.py`).
4. Stage-4 VLA bridges:
   - `/scratch/jjyeung/orch_home_distill/work_vla_libero_s2/` (`libero_contact_dataset.py`, `train_spatial_v2_libero.py`, `eval_spatial_v2_libero.py`, `orchard_vla_libero_s2_launch.sh`)
   - `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla/spatial_v2_nav_bridge.py` & `orchard_nav_s2_launch.sh`

## Mandate (Zero Rubber-Stamping, Source-Backed Only)
### Part A — Code & FSDP2 Admission Audit (`Spatial-V2 v1.1` + Stage-4 Bridges)
1. **Verify ALL 7 residual items from `audit_g0_v3_codex.md`** are closed in source.
2. **Audit ALL new `v1.0` & `v1.1` modules (`QueryConditionedSE3RelationalSlots`, `StructuredSE3ControlSlots` 4D pooling, `WholeVisMask25`, `slot_gate_init`, `QwenMicroGrounder` + `compute_micro_grounder_loss` + `load_qmg_checkpoint`, `_compute_zhi_loss`, `MultiStreamStage2Dataset` (`stage1b_mask_targets`, `HabMultiFov`, `Dyn4D`), `CanonicalContactHead`, `orchard_stage2_launch.sh`, and Stage-4 LIBERO/Nav bridges):**
   - **Legacy compatibility:** With v1.0/v1.1 flags off, are 0 extra params allocated and 0 legacy paths altered?
   - **P0.5 zero gold-answer leakage:** Can ANY gold answer token or padding leak through `L0`/`L8` into `QwenMicroGrounder`, `StructuredSE3ControlSlots`, `QueryConditionedSE3RelationalSlots`, or `qmg_sup_out`?
   - **4-Rank FSDP2 collective & DTensor safety:** Check EVERY conditional branch (`qmg_valid`, `has_4d_teacher`, `whole_vis_mask_prob`, `MultiStreamStage2Dataset` mixed streams across ranks, `load_qmg_checkpoint`, `conv1d` FP32 ownership, `QueryConditionedSE3RelationalSlots` 1D params, `CanonicalContactHead`, `work_vla_libero_s2`, `spatial_v2_nav_bridge.py`) for ANY rank-dependent collective order, unused-param grad sync hang, or dtype hazard.
   - **Exact `SE(3)` invariance & zero `.detach()`** on student depth/pose/slots/relational tokens/canonical contact.
   - **Honest Orchard `4× H100` launchability:** Check `orchard_stage2_launch.sh` against real Orchard paths (`/tmp` staging, `e_sv` Python env, `da3-src` PYTHONPATH, `B0` vs `m544` init, GCS URIs) for any silent crash or OOM hazard.

### Part B — Decisive Scientific Ruling on `B1 10k` (`-29.8 pp +Cam HARM`) -> `Spatial-V2 v1.1` Stage-2 Init & Anti-Drift Recipe
Given that `B1` (`step-544`) suffered `-29.79 pp` zero-demo `+Cam` collapse vs clean `B0` (`Qwen3.5-9B`, `87.2%` `LIBERO-Spatial` / `83.24%` `+Cam`):
1. Should `Spatial-V2 v1.1` Stage-2 initialize `--init-ckpt` from **clean `base Qwen3.5-9B` (`B0`)** instead of `step-544` (`B1`)?
2. Should Stage-2 pass **`--freeze-qwen-vision`** (keeping base `Qwen3.5` ViT 100% intact while training ONLY `vision_lora` `B=0` rank-16 tail LoRA + `Arm C` + `QMG` + `SE3` slots + low-LR LLM)?
3. Give exact recommended Stage-2 `4× H100` hyperparameters (`steps`, `lm_lr`, `frontend_lr`, `head_lr`, `hab_mix_prob`, `dyn4d_mix_prob`, `whole_vis_mask_prob`, `slot_gate_init`, `use_gauge_twins`, plus any lightweight anti-drift safeguard) so our single sealed checkpoint BOTH beats `B1` on 7-bench Spatial QA AND beats **`B0`'s `87.2%` / `83.24% +Cam`** bar on LIBERO and `N1_v3` on R2R-CE!

## Output Format
Start with **Verdict:** ONE of `ADMIT_STAGE2`, `ADMIT_STAGE2_WITH_MINOR_FIXES`, or `HOLD`, followed by:
1. Closure table for all 7 `audit_g0_v3_codex.md` items.
2. Findings table (`P0` / `P1` / `P2` only, exact `file:line`, concrete failure mode — zero fluff).
3. Crisp Part B Stage-2 Init & Hyperparameter Ruling (`B0` vs `B1`, `--freeze-qwen-vision`, exact launch flags).
4. Final `4× H100` Stage-2 launch readiness checklist.
