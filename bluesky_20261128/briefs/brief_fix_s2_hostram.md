# Lane: `spatial_v2_v11/fix_s2_hostram` — Fix Stage-2 Host-RAM OOM (`236 GiB -> ~65 GiB` Staggered Load + `forkserver` + `malloc_trim` + `512G` + Observability)

## Root Cause (Verified by `diag_s2_hostram` on `JOB_ID=177075`)
Orchard `4x H100` Stage-2 Job `177075` hit `sacct MaxRSS=235.53 GiB / 256 GiB` and died silently at step `143/1000` (epoch 10 rollover) because:
1. All 4 ranks materialized full FP32 `B0` 9B + `DA3` + `v5` + `QMG` + `DA3` teacher simultaneously on CPU (`~59 GiB × 4 = 236 GiB`) and glibc retained the freed ~50 GB heap without `malloc_trim(0)`.
2. `DataLoader(num_workers=2)` forked 8 workers FROM parents holding ~50 GB retained heap, causing CoW page duplication, and epoch rollover called `iter(train_loader)` BEFORE destroying the previous iterator (briefly 16 CoW workers -> crossed `256 GiB` cgroup limit!).

## Strict File Scope (DO NOT touch `stage2_model.py`, `stage3_data.py`, `train_stage3.py`, `eval_*.py`, `work_nav_e2e_vla/`, `work_vla_libero_s2/` — Stage-3 audit is running!)
ONLY edit:
- `/scratch/jjyeung/orch_home_distill/spatial_v2/train_stage2.py`
- `/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_stage2_launch.sh`
- `/scratch/jjyeung/orch_home_distill/spatial_v2/tests/test_spatial_v2_v1.py`

## Exact Required Fixes
1. **Staggered 4-Rank Student + Teacher Loading + `malloc_trim(0)` (`train_stage2.py`):**
   - Inspect how `train_stage3.py:530-550` staggers rank-by-rank loading (`for r in range(world_size): if rank == r: ... dist.barrier()`).
   - Apply the EXACT same rank-by-rank staggering to `SpatialV2Model(...)` construction + `.to(device)` + `gc.collect()` + `_malloc_trim()` (safe ctypes `libc.so.6` `malloc_trim(0)` wrapped in `try/except`) + `dist.barrier()`, BEFORE FSDP2 `fully_shard` (verify FSDP2 collective order stays 100% symmetric across all ranks!).
   - Also stagger the offline `DA3GiantTeacher` load rank-by-rank (`load -> .to(device) -> gc.collect() -> _malloc_trim() -> dist.barrier()`) AND call `gc.collect(); _malloc_trim()` once more right before creating/iterating `train_loader`!
2. **Eliminate DataLoader Worker CoW Explosion (`train_stage2.py` + `orchard_stage2_launch.sh`):**
   - In `train_stage2.py`, when `num_workers > 0`, pass `multiprocessing_context="forkserver"` to `DataLoader` (so workers spawn from a tiny clean zygote instead of inheriting a 50 GB parent heap!). Keep `persistent_workers=False` so `MultiStreamStage2Dataset.set_epoch()` updates the stream mix cleanly each epoch!
   - At epoch rollover (`StopIteration` on `data_iter`), explicitly `del data_iter; gc.collect()` BEFORE calling `data_iter = iter(train_loader)` so old worker processes shut down completely before new workers spawn!
   - In `orchard_stage2_launch.sh`, export `MALLOC_ARENA_MAX=2` and `PYTHONUNBUFFERED=1`!
3. **Full Crash & Memory Observability (`train_stage2.py` + `orchard_stage2_launch.sh`):**
   - At top of `main()` in `train_stage2.py`: enable `faulthandler.enable(all_threads=True)` (and `faulthandler.register(signal.SIGUSR1, all_threads=True)` if available).
   - Every 10 steps (and step 1), log `host_rss_gib` (from `/proc/self/status` `VmRSS`), `child_rss_gib` (sum of child worker `VmRSS` via `/proc/<pid>/task/*/children` or `psutil` if present), and `cgroup_mem_gib` (reading `/sys/fs/cgroup/memory.current` or cgroup v1 fallback, `try/except` safe) into `rec` AND the stdout `[step ...]` line!
   - In `orchard_stage2_launch.sh`, raise `#SBATCH --mem=512G` (half of Orchard's `1.82 TB` 8-GPU node, giving `> 6x` headroom over our fixed `~65–85 GiB` RSS!).
4. **Tests & Verification (`trinity-2-28.ib`, `CUDA_VISIBLE_DEVICES=""`):**
   - Add unit tests in `spatial_v2/tests/test_spatial_v2_v1.py` verifying:
     (a) `_malloc_trim()` and host/cgroup RSS reader helpers run cleanly without errors;
     (b) 2-rank CPU FSDP2 staggered load + `forkserver` / epoch-rollover cleanup path succeeds with zero deadlocks;
     (c) `orchard_stage2_launch.sh` has `#SBATCH --mem=512G`, `MALLOC_ARENA_MAX=2`, `PYTHONUNBUFFERED=1`, and passes `bash -n`.
   - Sync ONLY the 3 modified files to `trinity-2-28.ib` via `.ib` tar pipe and run `/scratch/jjyeung/envs/p1cpu/bin/python -m pytest -q /scratch/jjyeung/orch_home_distill/spatial_v2/tests/test_spatial_v2_v1.py` (and full `spatial_v2/tests/` once verified) until **100% PASS**.
   - **DO NOT upload to GCS or submit any Orchard job yet** — Stage-2 relaunch waits for explicit user OK!
   - Report back in <= 12 lines with exact changed files, pytest count, and `bash -n` result.

## Hard Constraints
- NEVER submit or launch any Slurm/Orchard job.
- NEVER edit `stage2_model.py`, `native_slots.py`, `config.py`, `stage3_data.py`, `train_stage3.py`, `eval_*.py`, `work_nav_e2e_vla/`, or `work_vla_libero_s2/`.
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER touch GPUs on `trinity-2-28`.
