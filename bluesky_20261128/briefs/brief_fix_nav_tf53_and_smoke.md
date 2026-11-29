# Lane: `spatial_v2_v11/fix_nav_tf53_and_smoke` — Fix `transformers==5.3.0` `create_causal_mask` in `work_nav_e2e_vla/nav_policy.py` & Pass Orchard `N0` 20-Step Smoke

## Context
Orchard `N0` 20-step FSDP2 smoke Job `177184` (`a15_cot_apnav0s2`, `orchard-community-2`, `MaxRSS=166 GiB / 512 GiB`) passed ALL staging, preflight (`torch=2.6.0+cu124`, `transformers=5.3.0`, `fsdp2_pytree=OK`), `72/72` FP32 GDN, all 5 `EXCLUDE_SCENES` (`59,111` samples / `56` scenes), `weights_vram=8.77 GiB`, FSDP2 sharding, and NCCL init — and failed on forward step 1 at:
```text
work_nav_e2e_vla/nav_policy.py:665 _run_lm_taps -> create_causal_mask(...)
TypeError: create_causal_mask() missing 1 required positional argument: 'cache_position'
```

## Scope (ONLY `work_nav_e2e_vla/` and read-only check of `work_vla_libero_s2/` — NEVER edit `spatial_v2/`, where `fix_audit_stage3` is running!)

## Exact Steps
1. **Fix `nav_policy.py:665` & audit all `transformers==5.3.0` calls in `work_nav_e2e_vla/` (and check `work_vla_libero_s2/`):**
   - Run `rg -n "create_causal_mask|register_dataclass" /scratch/jjyeung/orch_home_distill/work_nav_e2e_vla /scratch/jjyeung/orch_home_distill/work_vla_libero_s2`.
   - Fix `work_nav_e2e_vla/nav_policy.py` (`_run_lm_taps` around line 665, and any other call site in `work_nav_e2e_vla/`): pass `cache_position=pos_1d` (matching `spatial_v2/stage2_model.py`'s `_create_causal_mask_compat` pattern so it works identically on BOTH `transformers==5.3.0` AND `5.12.1`!).
   - Also check `train_nav_vla.py` for any `transformers==5.3.0` or `torch==2.6.0` hazard during forward/backward/export/cold-reload (and check `work_vla_libero_s2/` read-only — report any hit if found!).
2. **Sync to `trinity-2-28.ib` & Verify Pytest Under BOTH `p1cpu` AND `transformers==5.3.0` (`/scratch/jjyeung/pydeps/tf530`):**
   - Sync edited `work_nav_e2e_vla/` files to `trinity-2-28.ib` via `.ib` tar pipe.
   - Run `pytest -q test_nav_qwen35_fsdp2.py test_nav_s2_bridge.py test_nav_e2e.py` on `trinity-2-28.ib` (`CUDA_VISIBLE_DEVICES=""`) under BOTH default `p1cpu` AND `PYTHONPATH=/scratch/jjyeung/pydeps/tf530:...` (`transformers==5.3.0`!) until **100% PASS**.
3. **Repack & Upload Updated `nav_e2e_code_v3_fsdp2.tar.zst` + `.sha256` to GCS:**
   - Pack `/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla` (excluding `runs/`, `data/`, `out/`, `cache/`, `__pycache__`, `*.pyc`, `*.pt`, `*.tar*`) into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_e2e_code_v3_fsdp2.tar.zst`, compute `.sha256`, and upload both to `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
4. **Re-Run & Verify 20-Step `N0` FSDP2 Smoke (`a15_cot_apnav0s3`) on Orchard `advanced` (`--mem=512G`):**
   - Check `squeue -u "$USER"` and confirm zero `advanced` jobs running (NEVER collide with Stage-2!).
   - Submit with shell-exported `EXCLUDE_SCENES` (NOT inside `--export=`) and `--mem=512G` (no conflicting `--gres=gpu:4`!).
   - **Mandatory Monitoring Cadence (USER-RULING 2026-11-25):** Check BOTH `squeue` AND log progress every **1 minute** (batched SSH, `<= 1/min`); two empty 1-min checks mean debug immediately.
   - Verify ALL criteria: `sacct COMPLETED 0:0`, `MaxRSS`, all 5 `EXCLUDE_SCENES` filtered, `72/72` FP32 GDN before/after wrap & export, 20 finite steps, GPU peak VRAM/rank (`< 72 GiB`), `sec/step` & `2,500`-step ETA, `--verify-cold-reload` `< 1e-6` parity, and verified GCS upload!
   - On 100% PASS: cancel our stale `preempt` smoke `177070` (`scancel 177070`; NEVER touch `174491`/`174492`), and **DO NOT launch full 2,500-step `N0`** without orchestrator instruction.
   - Write receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_nav_n0_smoke20_r2.md` and report back in <= 15 lines.

## Hard Constraints
- NEVER edit `spatial_v2/` or `work_vla_libero_s2/`.
- NEVER launch the full 2,500-step `N0` run automatically.
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER touch GPUs on `trinity-2-28` or `lv_pre0`/`lv_pre1` (`174491`/`174492`).
- NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`.
