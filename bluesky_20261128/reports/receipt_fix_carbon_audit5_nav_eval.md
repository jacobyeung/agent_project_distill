# Receipt: Carbon audit #5 fixes, portable Orchard `eval_nav` (2026-11-29)

**Verdict:** both P0s and all five P1s are fixed. All four nav test files pass on trinity-2-28 (CPU only, torch 2.11.0+cpu, fresh tree): **53/53 in p1cpu** (transformers 5.12.1) and **53/53 in tf530** (transformers 5.3.0). `bash -n` returns rc 0 on both shell scripts. The new code tar is on GCS and passes `zstd -dc | tar -tf -` and a re-download `sha256sum -c`. No Git, Slurm, GPU or deletion was used. Nothing was submitted. Habitat EGL on H100 is still untested; the launcher probes it at job start and fails closed.

## GCS
| object | bytes | sha256 |
|---|---|---|
| `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` (new) | 122,595 | `f123fac9885fbd4109dc83d899e8f116880eea9325c59a32617a05fabe3bcdbe` |
| `…/nav_e2e_code_v3_fsdp2.tar.zst.prev_audit5` (+ `.sha256.prev_audit5`) | 116,108 | `b19c7db688095665b11c56121624e88512165c7867c71f79efcf9a7d184db3f0` |

- **Same entries:** the new tar has the same 24 entries in the same order as the old one (0/0 owner).
- **Changed files:** exactly four, all in `work_nav_e2e_vla/`: `eval_nav_closed_loop.py`, `nav_policy_worker.py`, `orchard_eval_nav_launch.sh` and `test_nav_eval_orchard.py`. Every other entry byte-matches the old tar.
- **Checks:**
  - All extracted files byte-match `/scratch/jjyeung/repo_distill_push`.
  - The re-downloaded tar passes `sha256sum -c` and `cmp` against the local build.
  - The listing returns rc 0/0.
- **Upload:** the tar and sidecar went up single-stream through `gcloud_orchard.sh` only.
- **Local copies:** `bluesky_20261128/stage/nav_code_audit5/{live,new,redl}`.

## Fixes (`/scratch/jjyeung/repo_distill_push`; pre-edit copies in `reports/audit5_backup/*.prev_audit5`)
- **P0-1:** the bundle byte total is now an exact Python integer sum (`tree_bytes`, `HAB_PY -I`). The awk `%d` is gone, and both the remote and local counts must be integers.
- **P0-2 + P1-3, bundle detection:**
  - A bundle counts as Spatial-V2 if it carries any of `nav_bridge_config.json`, `model_config.json` or `bundle_config.json`. N0/N1 bundles carry none of these.
  - For a directory URI, one top-level `gcloud storage ls` decides the type. A listing error or an empty listing exits 4 and prints gcloud's stderr, before the pull.
  - For a `.tar.zst` bundle, an archive holding one top-level directory is unwrapped. The extracted files are then classified.
  - The staged files always decide the final type. Whenever `IS_S2=1` and DA3 is not staged yet, the launcher stages DA3 src + deps and reruns the worker import preflight, which includes `depth_anything_3.cfg` and `addict`. A bundle the listing marked Spatial-V2 that stages without any marker exits 3.
- **P1-1:** each shard starts as `( exec env CUDA_VISIBLE_DEVICES=… LD_LIBRARY_PATH=… NAVRUN_ROOT=… PYTHONPATH=… "${HAB_PY}" -B … ) &`. `EVAL_PIDS[w]` is therefore the PID of `eval_nav_closed_loop.py` itself, and the launcher logs it (`[launch] w<i> eval pid=`).
- **P1-2, EGL device mapping:**
  - `ldconfig` now runs with `/sbin:/usr/sbin` on PATH. Direct lookups in `/usr/lib/x86_64-linux-gnu`, `/lib/x86_64-linux-gnu`, `/usr/lib64`, `/lib64` and `/usr/lib*` back it up, for `libEGL.so.1`, `libOpenGL.so.0` and `libEGL_nvidia.so.0`.
  - `GPU_IDX[w]` maps each `CUDA_VISIBLE_DEVICES` entry, including a `GPU-<uuid>` or a unique UUID prefix, to its `nvidia-smi index`.
  - The probe always picks a worker GPU with a non-zero integer index, single-worker runs included. Index mode is tried before cvd mode. Single-worker on GPU 0 uses cvd, which is equivalent there.
  - UUIDs that do not map with more than one worker exit 4 before the pull. `HABITAT_GPU_MODE=index` requires integer indices.
  - `egl_probe.py` exits 3 with `EGL_PROBE_BAD_GPU_ID` on a non-integer id, with no `int()` traceback.
- **P1-4:**
  - Caller-relative paths are resolved first. The launcher then runs `cd "${WORK_ROOT}" && ulimit -c 0` right after creating `WORK_ROOT`.
  - The `MIN_TMP_GIB` default is now 90.
  - `orchard_submit_gcs.sh:50` `eval_nav` now passes `--no-requeue`.
- **P1-5, worker stdout:** `nav_policy_worker.py` now carries `_claim_protocol_stdout()`, mirroring the LIBERO worker:
  - When run as `__main__`, before the numpy, torch and `nav_policy` imports, it dups fd 1 to a private protocol stream and points fd 1 and `sys.stdout` at stderr.
  - `emit` writes only to that stream.
  - Importing the module (for the preflight) leaves stdout alone.
- **P1-5, merge:** `merge_worker_outputs` fails closed when shards disagree on any of `max_steps`, `image_size`, `hfov_deg`, `temperature`, `min_stop_steps`, `worker_ready.fast_deltanet_backend` or `worker_ready.action_exit_layer`. `summary.json` now also records `temperature` and `min_stop_steps`.

## Tests (`work_nav_e2e_vla/test_nav_eval_orchard.py`: 19 tests, 7 new)
- **>4 GiB byte sum:** a 5 GiB + 12,345 B sparse file in a directory bundle gives the exact `[stage] bundle bytes OK <total>`. A static check confirms the launcher contains no `printf "%d"`.
- **`.tar.zst` Spatial-V2 in `final_bundle/`:**
  - the bundle is unwrapped and reads as Spatial-V2 only after extraction;
  - DA3 is pulled after the bundle, and a second preflight reports `spatial_v2 1`;
  - both shards get `--spatial-v2-bundle …/final_bundle` and a worker PYTHONPATH that includes the DA3 src and deps;
  - the merged summary is uploaded.
- **Directory Spatial-V2 bundle with only `model_config.json`:** read as Spatial-V2 before the pull, and DA3 is staged once. An injected `gcloud ls` failure exits 4 before any bundle copy or `du`.
- **Direct-exec PID + SIGTERM:**
  - the eval PID's parent is the launcher;
  - the PID the launcher tracks equals the Python eval PID;
  - SIGTERM to the launcher gives rc 143, and the eval process and `nav_policy_worker.py` are both gone within 20 s.
- **EGL mapping (extra test):**
  - single worker on `CUDA_VISIBLE_DEVICES=2` selects `index` mode with `gpu_device_id=2`;
  - `GPU-fake0002,GPU-fake0003` maps to devices 2 and 3;
  - UUIDs that do not map exit 4 before the bundle;
  - the probe rejects `GPU-…` with rc 3.
- **fd-1 isolation:** a real `nav_policy_worker.py --tiny` runs with noise injected during the cold load and during steps: `print(end="")`, `sys.__stdout__.write` and raw `os.write(1, …)`. Every stdout line starts with `IPC_JSON:`, there are 5 replies, and all the noise lands on stderr.
- **Merge mismatch:**
  - a real `--max-steps 11` shard fails the merge;
  - so does each of the six other fields when tampered;
  - restoring the metas merges cleanly.
- **The new tests catch the old bugs:** run against the `.prev_audit5` code, all 8 new or changed checks fail.
  - The SIGTERM test reproduced P1-1: the eval process's parent was an intermediate bash, and both the eval process and the policy worker survived SIGTERM as orphans.
  - The fd-1 test showed the noise glued in front of `IPC_JSON:`.
  - The byte-sum test passes on old code under RHEL gawk, because 2-28 has no mawk. Only its static `%d` check fails there.

| check (trinity-2-28, `/scratch/jjyeung/nav_audit5_tests_20261129/final/`) | result |
|---|---|
| `bash -n` launcher / submit helper | rc 0 / rc 0 |
| p1cpu, transformers 5.12.1: `test_nav_e2e.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`, `test_nav_eval_orchard.py` | **53 passed**, 0 skipped (230 s) |
| tf530, transformers 5.3.0: same 4 files | **53 passed**, 0 skipped (225 s) |

The tested files are md5-identical to the 2-18 working tree (`final/md5.txt`).

## Open items
- **EGL on H100 is unverified.** The first Orchard smoke is the real test. The 4-episode command in `receipt_build_orchard_nav_habitat_eval.md` §5 is unchanged.
- **Submit helper:** `spatial_v2/orchard_submit_gcs.sh` is not inside the nav code tar. The `--no-requeue` fix takes effect wherever the helper is run from.
- **DA3 tars:** `da3_src.tar.zst` and `da3_deps.tar.zst` are still pulled without a sha256 check. This was outside the audit's scope.
- **Leftover processes:** the first old-code mutation run left 3 orphaned test processes on 2-28 (the P1-1 bug itself). I stopped them with SIGTERM.
- **No cross-check:** no cross-check agent was run on this fix.
