# Resume `fix_g0_p0_p1` (r4) — Execute GPU-5 FSDP2/BF16 Receipt, Final `pytest`, & Write `remediation_g0_v2.md`

You just updated `DEFAULT_DA3_ARCH_CONFIG` in `spatial_v2/arm_c_loader.py` right before `--max-turns 35`.
**GPU Allocation:** `trinity-2-28` GPU `5` ONLY (`CUDA_VISIBLE_DEVICES=5`, `/data3/shared/scripts/vnice/vnice.sh`). **NEVER touch GPUs 0..3, 4, 6, or 7.**

## Finish These Exact 3 Steps Now
1. Run `run_g0_v2_gpu5_fsdp2_receipt.py` on GPU `5` (`vnice.sh`) and save `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v2_gpu5_fsdp2_receipt.json` verifying: real BF16 + `fully_shard` (FSDP2) + real tokenizer + real `Arm C` (`ckpt_step_001000.pt`) + real `Qwen3.5`, actual `fp32` protected tensor values (`1.0001` precision) INSIDE forward & after reload, `P0.3` CameraDec/DualDPT/pose under BF16+autocast, `P0.5` zero gold-answer leakage (`0.0`), and offline cold-reload parity (`HF_HUB_OFFLINE=1`, zero teacher files, zero Trinity YAML path) + resumed backward step.
2. Run full `OMP_NUM_THREADS=4 /scratch/jjyeung/envs/p1cpu/bin/python -m pytest -v spatial_v2/tests/` verifying 100% PASS after your final edits.
3. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/remediation_g0_v2.md` mapping EVERY checkbox `P0.1–P0.8` and `P1.1–P1.10` to its exact `file:line`, test name, and GPU-5 receipt.
