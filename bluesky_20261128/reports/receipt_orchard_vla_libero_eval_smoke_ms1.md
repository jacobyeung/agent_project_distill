# Receipt: Orchard VLA LIBERO eval-only smoke `ms1` (job 177434): FAILED, not retried

## Outcome
- Orchard job `177434` (`a15_vla2_evsm`, `advanced`/`adv_4gpu_qos`, `orchard-community-1`) was submitted once at 2026-11-29T23:44:24Z, started at 23:46:26Z, and ended `FAILED 1:0` after `00:01:17`. Batch-step MaxRSS was `43864264K` (41.8 GiB of 512 GiB), mostly the page cache from the bundle pull.
- No eval output exists: `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/evalonly_s4_vla2_smoke20_r5_ms1/` matches no objects. No acceptance check (preflight client line, `single_checkpoint_verified`, cells, latency) could run.
- I made no retry, no code edit, no Git operation, no deletion, and no write to Orchard `/project` or `/home`. I left jobs `174491` and `174492` (preempt, PENDING) alone and did not launch Stage-2.

## What passed before the failure
- The code tars were verified: `vla_libero_s2_code_v1.tar.zst` with sha256 `2f1098cc64ee…d676` (the GCS `.sha256` matches; the copy on GCS is byte-identical to the local `orchard_vla_libero_s2_launch.sh`), plus `spatial_v2_code_s3_v11.tar.zst` (`159e269e…`).
- The `e_sv` preflight printed `OK … torch=2.6.0+cu124 transformers=5.3.0`.
- The eval-only bundle pull finished and was verified: 43,346,873,496 B in about 33 s at 1.3 GiB/s.
- The LIBERO-master and LIBERO-plus configs were written to `/tmp`.
- The eval started at 23:47:35Z with `cells=libero_spatial:1,plus_camera:libero_spatial MUJOCO_GL=osmesa max_tasks=1 max_eps_per_task=1`.

## Root cause (confirmed)
The `e_lb` client built the in-process `SpatialV2LiberoPolicy` instead of `RemoteSpatialV2LiberoPolicy`. The call chain was `eval_spatial_v2_libero.py:1282` → `:140` → `spatial_v2/__init__.py` → `arm_c_loader.py:26`, which raised `ModuleNotFoundError: No module named 'safetensors'`.

The launcher never enabled split-env mode:
1. `orchard_vla_libero_s2_launch.sh:255` sets `SPLIT_EVAL_ENV=1` only if `readlink -f $EVAL_PYTHON_BIN` differs from `readlink -f $PYTHON_BIN`.
2. On Orchard, `e_lb` and `e_sv` are uv venvs over the same base interpreter, so both `bin/python` paths resolve to `/project/community/jjyeung/45e92888780e/py/cpython-3.10.22-linux-x86_64-gnu/bin/python3.10`.
3. The comparison is therefore false and `SPLIT_EVAL_ENV` stays 0.
4. As a result, `POLICY_ARGS` (`--policy-python`/`--policy-pythonpath`) was empty, `eval_client_preflight` was skipped (the log has no `Split-env eval:` line), and the client also kept the `e_sv` PYTHONPATH.

The 39/39 dual-env tests missed this because they never used two venvs that share one interpreter.

## Proposed fix (not applied; needs a code owner and a new tar plus sha256)
At line 255, compare the venv prefixes, not the resolved interpreters. For example:
`[ "$(cd "$(dirname "$EVAL_PYTHON_BIN")/.." && pwd -P)" != "$(cd "$(dirname "$PYTHON_BIN")/.." && pwd -P)" ]`
You could also compare `sys.prefix` from each interpreter. Add a test fixture with two venvs over a shared base python.

## Side observation
`MUJOCO_GL=osmesa` came from `${ORCHARD_PROJECT}/st/gl` (`orch_gl_default`), not EGL. The rerun will exercise OSMesa unless `MUJOCO_GL=egl` is exported at submit.

## Command note
The brief's submit line `export A=… SBATCH_EXTRA="…" bash -s vla_libero_s2` would have run `bash` as an `export` argument, so the script would never have started. I submitted with `…; bash -s vla_libero_s2`, using the same variables in the same order.

## Artifacts
- Submit record: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_eval_smoke_ms1_submit.txt`
- Live logs and poll log: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_eval_smoke_ms1/{live.out,live.err,poll.log}`
- GCS live logs: `gs://cmu-gpucloud-jjyeung/orchard_live_logs/evalonly_s4_vla2_smoke20_r5_ms1/job_177434.{out,err}`
