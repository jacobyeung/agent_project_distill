# Lane: `spatial_v2_v11/fix_pytest_v11` — Fix `test_v11_structured_slots_real_4d_pooling_grad_flow` & Verify 69/69 PASS

## Context
Running `spatial_v2/tests/` CPU pytest on `trinity-2-28` gave **68 passed, 1 failed**:
- `FAILED spatial_v2/tests/test_spatial_v2_v1.py::test_v11_structured_slots_real_4d_pooling_grad_flow`
- Line 1182: `ImportError: cannot import name 'NativeGeoOutput' from 'spatial_v2.native_depth'. Did you mean: 'NativeGeometryOutput'?`

## Task (Edit on `trinity-2-18`, Verify on `trinity-2-28`)
1. Inspect `/scratch/jjyeung/orch_home_distill/spatial_v2/tests/test_spatial_v2_v1.py` around line 1182 and `/scratch/jjyeung/orch_home_distill/spatial_v2/native_depth.py` (dataclass definition of `NativeGeometryOutput`) and `/scratch/jjyeung/orch_home_distill/spatial_v2/native_slots.py` (`StructuredSE3ControlSlots`).
2. Fix the import/construction in `/scratch/jjyeung/orch_home_distill/spatial_v2/tests/test_spatial_v2_v1.py` (and any real bug in `spatial_v2/` ONLY if the test genuinely reveals one—do NOT weaken assertions!).
3. Sync ONLY the edited file(s) from `trinity-2-18` to `trinity-2-28.ib:/scratch/jjyeung/orch_home_distill/spatial_v2/...` via single `.ib` tar pipe (`tar -C /scratch/jjyeung/orch_home_distill -cf - <changed_rel_paths> | ssh -o BatchMode=yes trinity-2-28.ib 'tar -C /scratch/jjyeung/orch_home_distill -xf -'`).
4. Run targeted test first, then the FULL `spatial_v2/tests/` CPU pytest on `trinity-2-28.ib` (`CUDA_VISIBLE_DEVICES=""`):
   ```bash
   ssh -o BatchMode=yes trinity-2-28.ib 'CUDA_VISIBLE_DEVICES="" PYTHONPATH=/scratch/jjyeung/orch_home_distill:/scratch/jjyeung/geo_bakeoff_kit/assets/da3-src:/scratch/jjyeung/geo_bakeoff_kit/runtime/site /scratch/jjyeung/envs/p1cpu/bin/python -m pytest -q /scratch/jjyeung/orch_home_distill/spatial_v2/tests/'
   ```
5. Also run `bash -n /scratch/jjyeung/orch_home_distill/spatial_v2/orchard_stage2_launch.sh` to verify shell syntax.
6. Report back in <= 12 lines with exact changed files, test pass count (must be `69 passed` / 0 failed), and runtime.

## Hard Constraints
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run any Git commands (the orchestrator owns Git).
- NEVER touch GPUs on `trinity-2-28` (`CUDA_VISIBLE_DEVICES=""`).
