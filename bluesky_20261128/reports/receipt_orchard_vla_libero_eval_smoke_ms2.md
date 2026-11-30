# Receipt: Orchard VLA LIBERO eval-only smoke `ms2` (job 177435): FAILED, not retried

## Outcome
- I submitted Orchard job `177435` (`a15_vla2_evsm2`, `advanced`/`adv_4gpu_qos`, `--time=01:30:00`) once, at 2026-11-30T00:04:30Z. It ran on `orchard-community-1` from 00:06:37Z and ended `FAILED 1:0` after `00:00:44`. Batch-step MaxRSS was `726392K` (0.69 GiB of 512 GiB).
- The job produced no eval output: `gs://cmu-gpucloud-jjyeung/vla_libero/spatial_v2/evalonly_s4_vla2_smoke20_r5_ms2/` matches no objects. None of the acceptance checks (client preflight line, `single_checkpoint_verified`, 72/72 FP32 GDN, cells, latency) could run.
- I made no retry, no code edit, no Git operation and no deletion. I wrote nothing to Orchard `/project` or `/home`; the job's logs and work tree live in node-local `/tmp`. I left jobs `174491` and `174492` (preempt, PENDING) alone and did not launch Stage-2.

## What passed
- **Preflight:** the queue held only `174491`/`174492`. The dry run showed `advanced`, `-J a15_vla2_evsm2` and `--time=01:30:00`. Orchard had no `GCS_CODE_TAR`/`GCS_EXTRA_CODE_TAR`/`ORCH_BUCKET` override, so the defaults applied: `vla_libero_s2_code_v1.tar.zst` plus `spatial_v2_code_s3_v11.tar.zst`. I re-downloaded the code tar and it hashed to `fad93b9635f6…5a2c2b`, matching the GCS sidecar.
- **Code tars:** both tars were fetched and verified on the node (`[orch_submit] verified code`).
- **`e_sv` preflight:** `[preflight] OK … torch=2.6.0+cu124 transformers=5.3.0`.
- **The venv-symlink fix works on hardware:** `SPLIT_EVAL_ENV=1 (client …/envs/e_lb/bin/python, policy …/envs/e_sv/bin/python)`. That is the JOB 177434 bug, now fixed.

## Root cause (confirmed from the logs)
The `e_lb` client import preflight (`orchard_vla_libero_s2_launch.sh:272-290`) died on `import robosuite`:
1. In split-env mode the launcher puts `${ORCHARD_LIBERO_ROOT}/kit/shims` first on the client `PYTHONPATH` (`:266-268`, `EVAL_KIT_SHIMS` defaults to 1).
2. `kit/shims/sitecustomize.py` on Orchard redirects robosuite's hardcoded `/tmp/robosuite.log` to `os.environ.get("VLA_LOG_DIR", "/scratch/jjyeung/vla_env/logs")/robosuite.log`. The shim copy is saved at `logs/vla_libero_eval_smoke_ms2/shim_sitecustomize.txt`.
3. Neither the launcher nor `orchard_submit_gcs.sh` sets `VLA_LOG_DIR`. The fallback is a Trinity path, and Orchard has no `/scratch` (`ls: cannot access '/scratch'`).
4. `robosuite/utils/log_utils.py:71` → `FileNotFoundError: '/scratch/jjyeung/vla_env/logs/robosuite.log'` → `FATAL: Eval client import preflight failed`. The `robosuite.macros_private` warning that comes first is benign.

The dual-env tests missed this because their fake kit has no `sitecustomize.py` shim and their fake interpreter never imports robosuite.

## Fix options (not applied; need orchestrator OK)
- **Rerun with no code change:** add `VLA_LOG_DIR=/tmp` to the submit `export` line (`--export=ALL` carries it into the job). `/tmp` always exists and is job-private on Orchard. `FileHandler` does not create directories, so the directory must already exist. That rules out a fresh `/tmp/<sub>`.
- **Code fix:** in the launcher's split-env block, add `export VLA_LOG_DIR="${VLA_LOG_DIR:-${WORK_ROOT}/logs}"; mkdir -p "${VLA_LOG_DIR}"` (`WORK_ROOT` is `/tmp/a15_vla2_<tag>`, `:103`). Add a fixture shim to the dual-env test that imports a fake robosuite which opens `/tmp/robosuite.log`. This needs a new tar and sha256.

## Artifacts
- Submit record: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_eval_smoke_ms2_submit.txt`
- Dry run, raw submit output, live logs and poll log: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/vla_libero_eval_smoke_ms2/{dryrun.txt,submit_raw.txt,live.out,live.err,poll.log,shim_sitecustomize.txt}`
- GCS live logs: `gs://cmu-gpucloud-jjyeung/orchard_live_logs/evalonly_s4_vla2_smoke20_r5_ms2/job_177435.{out,err}`
