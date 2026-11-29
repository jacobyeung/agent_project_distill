# Lane: `spatial_v2_v11/fix_vla_fsdp2_torch26` — Fix `torch 2.6` FSDP2 `reduce_dtype=None` Check in `work_vla_libero_s2/geo_to_base.py`

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_orchard_vla_libero_s2_smoke20.md`.
Orchard `JOB 177298` passed live-log mirroring, SHA-256 checks, import preflight (`torch 2.6.0+cu124`, `transformers 5.3.0`, `addict`, `depth_anything_3`, `spatial_v2`, `geo_to_base`), 43 GB Stage-3 bundle pull, and `d5_s0` subset preflight (`50` episodes), then failed during FSDP2 wrap at `work_vla_libero_s2/geo_to_base.py:383`:
`FSDP2 FP32 protection violated on canonical_contact.fusion_gate_mlp: param_dtype=float32, reduce_dtype=None`.
In `torch 2.6`, `MixedPrecisionPolicy.__post_init__` sets `reduce_dtype = None` whenever `reduce_dtype == param_dtype` (`None` means gradients reduce in `param_dtype`, i.e. FP32).

## Exact Tasks (ZERO Touch to `spatial_v2/`, ZERO Orchard Jobs, ZERO Git, ZERO Deletions!)
1. **Audit & Fix `reduce_dtype` checks across `work_vla_libero_s2/` (and check `work_nav_e2e_vla/` read-only for the same pattern!):**
   - Fix `work_vla_libero_s2/geo_to_base.py:383` (and any other `reduce_dtype` assertions in `work_vla_libero_s2/*.py`) so `mp.param_dtype == torch.float32` accepts `mp.reduce_dtype in (None, torch.float32)` (still rejecting `bfloat16`/`float16`!).
   - Also inspect `work_vla_libero_s2/train_spatial_v2_libero.py` for any other `torch 2.6` or `transformers 5.3.0` traps (`register_dataclass`, `create_causal_mask`, `cache_position`, `MixedPrecisionPolicy`, `AuxSlotReadout` / `cold_load_consolidated_bundle`, FSDP2 `fully_shard` order, `set_state_dict`, `state_dict` gather, `forkserver`) so the next `4x H100` smoke passes cleanly to step `20/20` + bundle export!
   - Also check `work_nav_e2e_vla/*.py` with `grep -n reduce_dtype` (read-only check; report if any similar check exists).
2. **Add regression test in `work_vla_libero_s2/test_vla_libero_s2.py`:**
   - Test that `verify_fsdp2_fp32_policy` (or the verifier at `geo_to_base.py:383`) PASSES when `MixedPrecisionPolicy(param_dtype=torch.float32, reduce_dtype=None)` (simulating `torch 2.6`'s canonicalized policy) AND still FAILS when `reduce_dtype=torch.bfloat16` or `param_dtype=torch.bfloat16`!
3. **Sync to `trinity-2-28.ib` & Run Dual-Env CPU Pytest:**
   - Sync edited `work_vla_libero_s2/*.py` to `trinity-2-28.ib:/scratch/jjyeung/orch_home_distill/work_vla_libero_s2/` (verify `md5sum`).
   - Run `work_vla_libero_s2/test_vla_libero_s2.py` (`CUDA_VISIBLE_DEVICES=""`) under BOTH `p1cpu` (`5.12.1`) and `tf530` (`5.3.0`).
4. **Repack & Upload ONLY `vla_libero_s2_code_v1.tar.zst` + `.sha256` to GCS:**
   - Keep old local tar as `*.prev_m5`, repack preserving member list, upload to `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst` + `.sha256` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, verify remote byte count & SHA-256!
   - **DO NOT touch `spatial_v2_code_s3_v11.tar.zst` or any `spatial_v2/` files** (concurrent `orchard_eval_qa_smoke_r3` is using it!).
5. Write concise receipt at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_vla_fsdp2_torch26.md` and report back in `<= 12` lines.

## Hard Constraints
- **DO NOT touch `spatial_v2/` or `spatial_v2_code_*.tar.zst`.**
- **ZERO Orchard/Slurm submissions, ZERO GPU use on `2-28`, ZERO deletions, ZERO Git.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
