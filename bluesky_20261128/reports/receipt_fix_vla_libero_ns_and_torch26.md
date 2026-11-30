# Receipt: LIBERO namespace-package binding + torch 2.6 init_states (Orchard JOB 177436), 2026-11-29

**Verdict:** fixed, tested and uploaded. `test_vla_libero_s2.py` passes **25/25 in p1cpu** (transformers 5.12.1) and **25/25 in tf530** (transformers 5.3.0) on trinity-2-28 (CPU only, torch 2.11.0+cpu, fresh tree). All 3 new tests fail on the old code. No Git, Slurm, GPU or deletion.

**New GCS sha256: `4ed8c67ab2d6c5c714995e960a8e4703cb381d69f26f4257559090e8a6058e57`** (78,628 B)
`gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst` (+ `.sha256`)

## 1. `eval_spatial_v2_libero.py`
- **New `_resolve_libero_module_file(libero_mod, benchmark_mod=None)`:** returns the first available of `libero.__file__`, `libero.libero.__file__` (imports `libero.libero` if it is not already loaded), `benchmark.__file__`, and the first `libero.__path__` entry (a directory). If all are empty, it raises a `RuntimeError` that names the PYTHONPATH fix.
- **Call site:** `run_libero_cell` now passes `libero_module_file=_resolve_libero_module_file(libero, benchmark)` instead of `libero.__file__`.
- **`verify_libero_installation_binding`:**
  - A `None` or empty `libero_module_file` fails closed with a clear error instead of `Path(None)`.
  - A directory anchor sets `pkg_root = mod_file`; a file anchor sets `pkg_root = mod_file.parent`.
  - `task_classification.json` is checked at `pkg_root/libero/benchmark/`, `pkg_root/benchmark/` and `pkg_root/`, so all anchor forms resolve.
  - The `expected_libero_root` check and the fail-closed rules are unchanged.
- **Other uses:** no other code reads `libero.__file__` or calls `torch.load`. The only `torch.load` is inside LIBERO's `suite.get_task_init_states()` (eval line ~1088). `get_libero_path(...)` and the `$LIBERO_HOME/libero/libero/benchmark/task_classification.json` reads (`_load_plus_camera_task_ids`, `plus_camera_ids_provenance`) do not depend on `__file__`.
- **Namespace caveat:** if both trees are on `sys.path`, `libero.__path__` merges them. The anchor follows `libero.libero`, which is the tree first on PYTHONPATH and the one actually imported. The launcher prepends `CELL_ROOT`, and `--expected-libero-root` rejects a wrong tree.

## 2. `orchard_vla_libero_s2_launch.sh`
- Section 8 now runs `export TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1` right after `MESA_SHADER_CACHE_DIR`, `__GL_SHADER_DISK_CACHE_PATH` and `PYTHONNOUSERSITE`, and before `COMMON_EVAL_ARGS`. This matches kit `vl_env.sh:6`.
- Every eval client inherits it: synthetic, per-cell and single-process paths, plus the policy worker it spawns.
- The `VLA_LOG_DIR` export (lines 254-257) is unchanged. `bash -n` returns rc 0.

## 3. New tests in `test_vla_libero_s2.py`
- **`test_libero_namespace_package_binding_master_and_plus_fail_closed`:** builds real PEP-420 trees (`<root>/libero/` with no `__init__.py`, plus `libero/libero/__init__.py` and `benchmark/__init__.py`, and `task_classification.json` for Plus only). It runs a real import in a subprocess and asserts `libero.__file__ is None`.
  - LIBERO-master binds 500 episodes and LIBERO-plus-main binds 376.
  - These cases fail closed: an ordinary cell on Plus, a +Cam cell on master, a wrong expected root in both directions, and a +Cam-sized suite with no `task_classification.json` and no "plus" path.
  - With both trees on PYTHONPATH, the namespace merges and the anchor follows the first tree.
- **`test_resolve_libero_module_file_fallback_chain_and_dir_anchor`:** covers every fallback step, the all-empty `RuntimeError`, the `None` file guard, and finding `task_classification.json` from all 3 anchor forms.
- **`test_orchard_launcher_exports_torch_force_no_weights_only_load_to_eval_client`:**
  - Under torch ≥ 2.6, a bare `torch.load` of a `torch.save`d numpy array fails without the variable. This is the JOB 177436 error.
  - With the variable unset in the caller, the launcher hands `TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1` to both eval cells, and each cell's bare `torch.load` succeeds.
  - The export sits inside Section 8, between the `MESA_SHADER_CACHE_DIR` export and `COMMON_EVAL_ARGS`.

## 4. Tests (trinity-2-28, `/scratch/jjyeung/fix_vla_libero_ns_20261129/`, driver `run_tests.sh`, logs `quick/`, `run1/`)
| check | result |
|---|---|
| `bash -n` launcher | rc 0 |
| old eval + old launcher + new tests (`tree_old`) | 3 failed, as expected; torch.load raised `Weights only load failed` |
| old `verify_libero_installation_binding(libero.__file__)` on a namespace tree | `TypeError: ... not 'NoneType'` (JOB 177436 reproduced) |
| new tests only | 3 passed |
| p1cpu, transformers 5.12.1 | 25 passed (86 s) |
| tf530, transformers 5.3.0 | 25 passed (79 s) |

The tested tree is md5-identical to the 2-18 working tree:

| file | md5 |
|---|---|
| eval | `5243c12c…` |
| launcher | `75365dd2…` |
| test | `74a86e2d…` |

## 5. Repack and upload (`/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nsfix_work/`)
- **Base:** the live object `fad93b96…5a2c2b`, which passed `sha256sum -c`. The staged `_vlalog` tar was never uploaded, so this repack carries both the `VLA_LOG_DIR` fix and this fix.
- **Repack:** `repack.py` keeps the same 7 `work_vla_libero_s2/*` members in the same order. It refreshes the eval script, launcher and test; the other 4 members are byte-identical to the repo (`repack_report.json`). All 7 extracted members `cmp`-match the repo.
- **Backups:** `vla_libero_s2_code_v1.tar.zst.prev_nsfix` and `.sha256.prev_nsfix` (`fad93b96…`).
- **Verification after re-download (`redl/`):**
  - `sha256sum -c`: OK.
  - `zstd -dc | tar -tf -`: rc 0 0.
  - The member list matches the base tar.
  - The bytes are identical to the local tar.
  - The extracted launcher has both the `TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1` and `VLA_LOG_DIR` exports, and the eval script uses `_resolve_libero_module_file`.
  - No `2>&1` was piped into `zstd` or `tar`.
- **Pre-edit copies:** `/scratch/jjyeung/repo_distill_push/bak_vla_libero_s2_pre_nsfix_20261129/`.
