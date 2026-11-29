# Receipt: Orchard Stage-4a LIBERO 20-step FSDP2 smoke (`s4_vla2_smoke20_r1`)

**Verdict: FAILED, deterministic code bug before step 1. No retry (lane rule).**

## Job
- Job `177298` (`a15_vla2_smk20`, `advanced`, 4x H100) ran on `orchard-community-3` from 2026-11-29 17:46:12Z to 17:49:58Z (3m46s, Pacific 09:46 to 09:49).
- `sacct`: `FAILED 1:0`; batch step MaxRSS 206 GiB of 512 GiB.
- Preempt jobs `174491` and `174492` were not touched; Stage-2 was not launched.

## Stages that passed
1. **Live-log mirror:** `gs://cmu-gpucloud-jjyeung/orchard_live_logs/s4_vla2_smoke20_r1/job_177298.{out,err}` both exist; local copies are `logs/vla_libero_s2_smoke20/live.{out,err}`.
2. **Code fetch:** both code tarballs passed SHA-256 verification.
3. **Import preflight:** `addict`, `depth_anything_3`, `torch 2.6.0+cu124`, `transformers 5.3.0`, `spatial_v2.stage2_model`, `work_vla_libero_s2.geo_to_base` all imported.
4. **Bundle and data:** the sealed Stage-3 bundle pulled from GCS at 1.6 GiB/s. The `d5_s0` subset preflight found 50 episodes present (the log does not print the frame count). The LIBERO master and plus configs were written to `/tmp`.

## Failure
`train_spatial_v2_libero.py:460` `apply_libero_fsdp2_mixed_precision` calls
`geo_to_base.py:383` `verify_fsdp2_fp32_policy(cc.fusion_gate_mlp, ...)`, which raised on rank 3:

```
RuntimeError: FSDP2 FP32 protection violated on canonical_contact.fusion_gate_mlp:
param_dtype=torch.float32, reduce_dtype=None (expected float32/float32)
```

**Root cause:** in torch 2.6, `MixedPrecisionPolicy.__post_init__` (`torch/distributed/fsdp/_fully_shard/_fsdp_api.py:49-55`) sets `reduce_dtype` to `None` whenever it equals `param_dtype`. `MixedPrecisionPolicy(param_dtype=float32, reduce_dtype=float32)` therefore always stores `reduce_dtype=None`. `None` means "reduce in param dtype", which is FP32, so the FP32 protection itself is correct. The verifier's strict `reduce_dtype != torch.float32` test rejects every correctly built FP32 group. The same check would also fail next on `canonical_contact` and `geo_to_base`.

**Fix (for the code owner; this lane made no edit):** in `work_vla_libero_s2/geo_to_base.py:383`, accept `reduce_dtype in (None, torch.float32)` when `param_dtype == torch.float32`. Better still, read the effective dtype (`mp.reduce_dtype or mp.param_dtype`) and record that effective value in the receipt. Then rebuild `vla_libero_s2_code_v1.tar.zst` under a new name with its `.sha256`, and resubmit the same command with a new `RUN_ID`.

## Not reached
The job never ran a training step, so it produced no `sec/step`, loss, VRAM figure, GatedDeltaNet 72/72 check, or `da3_metric_exported` value. It exported nothing to `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/s4_vla2_smoke20_r1/`, which is empty. The download step was skipped.

## Files
- Submit record: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_s2_smoke20_submit.txt`
- `sacct`, live logs and watch log: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_s2_smoke20/{sacct.txt,live.out,live.err,watch.log}`
