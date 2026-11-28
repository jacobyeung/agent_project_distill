# Resume `build_g0_unified_base` (r4) — Finish Real-Weights `Arm C` Parity, GPU-4 `G0` Admission Receipts & Report

You hit `--max-turns 30` right after fixing `spatial_v2/arm_c_loader.py` (`output_conv2_aux` safetensors matching).
**GPU Allocation:** Use `trinity-2-28` GPU `4` ONLY (wrap every GPU command in `/data3/shared/scripts/vnice/vnice.sh`, `CUDA_VISIBLE_DEVICES=4`). **NEVER touch GPUs 0..3 (`mgaur`), GPU `5` (`build_nav_e2e_vla`), or GPU `6` (`build_c2_mask_targets`).**

## Finish These Exact Steps Now (No Redoing Passing CPU Tests)
1. **Run `fast_eval.py` Real-Weights `Arm C` Parity on `2-28` GPU `4` (`vnice.sh`):**
   - Replay exact `Arm C` (`da3nested-giant-large` base + `kt6_s1a_arm_c_v1/ckpt_step_001000.pt` delta) via `ArmCFrontend` on the exact `53 × 16` `K1-heldout` captures, verifying 100% expected keys loaded, zero silent fallback, and exact parity (`rot_med` within `≤0.1°`, `d1` within `≤0.2 pp` of `result_kt6_arm_c.md`: `7.64°`, `92.37% <15°`, `9.48°` trans_dir, `0.0909` AbsRel, `95.38%` `d1`, `4.53°` grav, `5.07%` FoV). Save JSON receipt to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/arm_c_parity_53.json`.
2. **Run Real-Weights GPU-4 `G0` Admission Receipts (`reports/g0_receipts/`):**
   - `action_loss`-only gradient flow + finite-difference verification on live pose/depth/scale/mask/flow/bridge/LM taps (and QA-only gradient flow).
   - Gate-zero exact parent logit identity + `48`-tensor `fp32` `GatedDeltaNet` (`linear_attn.{A_log, norm.weight}`) verification across forward, optimizer step, consolidated export, and cold reload with `HF_HUB_OFFLINE=1` / no teacher files.
   - Real-RGB + real-`Arm C` + real-optimizer memory/throughput profile (peak VRAM, step latency, batch-1 RGB -> action latency) on GPU 4.
3. **Run Full `pytest` Suite (`test_g0_admission.py`, `test_stage2.py`, `test_dynamic_4d.py`, `test_spatial_v2.py`)** verifying 100% PASS after your final `arm_c_loader.py` edit.
4. **Write Final Report:** `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/build_g0_unified_base.md` summarizing every `Astra 6.2` Blocker A–D receipt, exact numbers, file/line map, and confirming `G0 = PASS` so the orchestrator can immediately push, launch Codex `gpt-6-astra` hostile review, and launch `Stage-1B`.
