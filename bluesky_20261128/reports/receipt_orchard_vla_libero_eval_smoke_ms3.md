# Receipt: Orchard LIBERO eval smoke ms3 (JOB 177436): FAILED

- **Result:** `sacct` reports `FAILED 1:0`, elapsed 00:04:03 (2026-11-29 19:12:35–19:16:38 Orchard time), node `orchard-community-1`, batch MaxRSS 82.7 GiB of 512 GiB. The job was submitted once and not retried.
- **Submit:** dry run verified `GCS_CODE_TAR=gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst` (sha256 `fad93b9635f6f15484c94b824159e940dc30ed4593dd8b78ea47f785243a5c2b`) and `GCS_EXTRA_CODE_TAR=.../spatial_v2_code_s3_v11.tar.zst`; both tars passed the sha256 check in the job.

## Verified on hardware before the failure
- The `VLA_LOG_DIR=/tmp` override fixed the ms2 blocker: `[preflight] eval client OK python=3.10.22 torch=2.6.0+cpu mujoco=3.2.3 robosuite=1.4.0`.
- `SPLIT_EVAL_ENV=1` (client `e_lb`, policy `e_sv`).
- The 43.3 GB `s4_vla2_smoke20_r5` bundle was pulled to `/tmp`.
- The policy worker came up with `mode=subprocess_worker`, `device=cuda`, `compute_dtype=bfloat16`, `fast_deltanet_backend=triton_fwdsub`, `single_checkpoint_verified=true`, `da3_metric_exported=false`, and `load_s=156.0`.
- Both LIBERO configs (master and plus) were written under `/tmp`, and `MUJOCO_GL=osmesa`.
- Not reached: the `72/72` FP32 GDN line was not seen in the live log, and no rollout ran, so there are no action chunks or latency figures. No eval outputs exist under `gs://.../evalonly_s4_vla2_smoke20_r5_ms3/`.

## Root cause (exact)
`eval_spatial_v2_libero.py:1005` passes `libero_module_file=libero.__file__` to `verify_libero_installation_binding`, and line 677 calls `Path(libero_module_file).resolve()`. The run raised `TypeError: expected str, bytes or os.PathLike object, not NoneType` on the first cell (`libero_spatial:1`, LIBERO-master), before any simulator step.

Neither `src/LIBERO-master/libero/__init__.py` nor `src/LIBERO-plus-main/libero/__init__.py` exists; only `libero/libero/__init__.py` does. The top-level `libero` (line 966, `import libero`) is therefore a PEP 420 namespace package whose `__file__` is `None`. The bug hits both cells.

## Suggested fix (not applied; this lane makes no code edits)
Bind the real package with `import libero.libero as _lb` and pass `libero_module_file=_lb.__file__`. Then check `pkg_root` in the binding logic, which becomes `.../libero/libero`: the existing `pkg_root/"benchmark"/"task_classification.json"` branch already covers the LIBERO-plus marker, and the `expected_libero_root` relative check still holds. Alternative: pass `list(libero.__path__)[0] + "/__init__.py"`. The fix needs a new code tar (new sha256) and one rerun of this same submit.

## Logs
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_eval_smoke_ms3/{live.out,live.err,poll.log}`; submit record `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_eval_smoke_ms3_submit.txt`.
