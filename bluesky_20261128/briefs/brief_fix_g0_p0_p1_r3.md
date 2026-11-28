# Resume `fix_g0_p0_p1` (r3) — Run Full `pytest`, Real GPU-5 FSDP2/BF16 Receipt & Write `remediation_g0_v2.md`

You finished all edits across `spatial_v2/` and `spatial_v2/tests/test_g0_admission.py` right before hitting `--max-turns 50`.
**GPU Allocation:** Use **`trinity-2-28` GPU `5`** ONLY (`CUDA_VISIBLE_DEVICES=5`, wrapped in `/data3/shared/scripts/vnice/vnice.sh`). **NEVER touch GPUs 0..3 (`mgaur`), GPU `4` (`Stage-1B`), GPU `6` (`bs3_fast_causal`), or GPU `7` (`bs3_slots_probe`).**
**Write Scope:** `/scratch/jjyeung/orch_home_distill/spatial_v2/` (NEVER touch `train_stage1b_geom.py`, `eval_stage1b_geom.py`, `stage1a_arm_c.py`, `train_arm_c.py`), `bluesky_20261128/reports/g0_receipts/`, and `bluesky_20261128/reports/remediation_g0_v2.md`.

## Finish These Exact Steps Now
1. Run full `OMP_NUM_THREADS=4 /scratch/jjyeung/envs/p1cpu/bin/python -m pytest -v spatial_v2/tests/` — fix any failing test until **100% of ALL 5 test suites + ALL new P0.1–P0.8 & P1.1–P1.10 regression tests PASS**.
2. Run a **real GPU-5 (`CUDA_VISIBLE_DEVICES=5`, `vnice.sh`) mixed-precision BF16 + `fully_shard` (FSDP2) + real-tokenizer + real-`Arm C` (`ckpt_step_001000.pt`) + real `Qwen3.5` forward/backward/optimizer-step/consolidated-export/offline-cold-reload (`HF_HUB_OFFLINE=1`, zero teacher files, zero Trinity YAML path dependency)** receipt script, verifying:
   - Actual `fp32` protected tensor values (`linear_attn.{A_log, norm.weight}`, `rotary_emb.inv_freq`, `visual.rotary_pos_emb`) INSIDE forward & after reload (`1.0001` precision survival)
   - `CameraDec`/`DualDPT`/SE(3) pose execution cleanly under BF16 model + autocast (`P0.3`)
   - Exact `P0.5` zero gold-answer leakage (`max_abs_diff == 0.0`)
   - Consolidated bundle cold-load reproduces logits, geometry, and actions within BF16 tolerance and passes a resumed backward step!
   - Save JSON receipt to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v2_gpu5_fsdp2_receipt.json`.
3. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/remediation_g0_v2.md` mapping EVERY single `P0.1–P0.8` and `P1.1–P1.10` checkbox to its exact `file:line`, test name, and GPU-5 receipt.
