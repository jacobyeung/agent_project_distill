# Receipt: VLA launcher venv-symlink split-env fix (Orchard JOB 177434), 2026-11-30

**Verdict:** fixed. `orchard_vla_libero_s2_launch.sh` now keeps e_lb and e_sv apart even when both `bin/python` symlinks point to the same base python3.10. The new regression test fails on the old launcher and passes on the new one. `test_vla_libero_s2.py` passes **21/21 in p1cpu** (transformers 5.12.1) and **21/21 in tf530** (transformers 5.3.0) on trinity-2-28 (CPU only, torch 2.11.0+cpu, fresh tree). New code tar sha256: **`fad93b9635f6f15484c94b824159e940dc30ed4593dd8b78ea47f785243a5c2b`**. No Git, Slurm, GPU or deletion.

## 1. Launcher (`/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/orchard_vla_libero_s2_launch.sh`)
- The new `py_env_identity()` returns the parent directory resolved with `pwd -P`, plus the basename. It never follows the final `python` symlink. A bare command name is resolved first with `command -v`. If `cd` fails, it falls back to the raw dirname.
- `SPLIT_EVAL_ENV=1` when `py_env_identity "$EVAL_PYTHON_BIN"` and `py_env_identity "$PYTHON_BIN"` differ. This replaces the `readlink -f` comparison.
- The launcher now logs `SPLIT_EVAL_ENV=<0|1> (client <id>, policy <id>)` to stdout.
- The header comment now describes the identity rule.
- `EVAL_PYTHON_BIN` and `PYTHON_BIN` keep their venv symlink paths. They are used unresolved for the preflight, the client and `--policy-python`.
- No other `readlink -f`, `realpath` or `resolve()` call in `work_vla_libero_s2/` touches a python binary. The `.resolve()` calls in the `.py` files act on `__file__` and LIBERO data roots only. The worker and client record `sys.executable` without resolving it.
- `bash -n` returns rc 0.

## 2. Regression test (`test_vla_libero_s2.py::test_orchard_launcher_split_env_when_venv_pythons_symlink_same_base`)
- **Setup:** fake `venvs/e_lb/bin/python` and `venvs/e_sv/bin/python` are both symlinks to one executable, `venvs/base/bin/python3.10`. The test asserts that the two `realpath`s are equal. The fake interpreter logs `$0`.
- **Asserts:**
  - `SPLIT_EVAL_ENV=1` appears in stdout.
  - In one shared log, the eval-client preflight runs exactly once and before the bundle `storage cp`. It is invoked as `e_lb/bin/python`.
  - Both eval cells run under `e_lb/bin/python` with `--policy-python <e_sv/bin/python>`, `--policy-pythonpath` and `kit/shims` on the client `PYTHONPATH`.
- **Control:** the same e_sv interpreter, reached through a symlinked bin directory, gives `SPLIT_EVAL_ENV=0`, with no preflight and no `--policy-python`.
- **Old launcher:** the test fails (`1 failed`) at the `SPLIT_EVAL_ENV=1` assert, and the old stdout has no `Split-env eval` line. This is the JOB 177434 path.
- **Fix to my first draft:** run1's new test failed on both envs because of a defect in the test, not the launcher. The preflight's `-c` script spans several log lines, so "eval client OK" was never on the `ARGV` line. In that same run, `SPLIT_EVAL_ENV=1` had already passed. The test now searches every log line. Run2 below is the final result.

## 3. Tests (trinity-2-28, `/scratch/jjyeung/fix_vla_venv_symlink_20261129/`)
| check | result |
|---|---|
| `bash -n` launcher | rc 0 |
| old launcher + new test (`tree_old`) | 1 failed (expected) |
| p1cpu, transformers 5.12.1 | 21 passed |
| tf530, transformers 5.3.0 | 21 passed |

- Logs: `run2/{bash_n,old_launcher,p1cpu,tf530}.log`.
- Driver script: `run_tests.sh`.
- The tested launcher and test are md5-identical to the 2-18 working tree (launcher `d6a58f38…`, test `48daba5c…`).

## 4. Code tar
| | sha256 | bytes |
|---|---|---|
| `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst` (new) | `fad93b9635f6f15484c94b824159e940dc30ed4593dd8b78ea47f785243a5c2b` | 74,324 |
| `…/vla_libero_s2_code_v1.tar.zst.prev_venvfix` (+ `.sha256.prev_venvfix`) | `2f1098cc64ee21399f6cfbcf09005c8a6b81e720d38fbb01b87731c38e68d676` | 73,538 |

- **How the tar was built:** it was repacked from the live object, keeping the same 7 members in the same order. Only the launcher and the test were refreshed. No other member differs from the working tree (`tars/repack_report.json`).
- **Before upload:** I re-hashed the live object to confirm it was still the repack base (`2f1098…`) and confirmed that no `.prev_venvfix` object existed.
- **Local checks:** `sha256sum -c` OK; `zstd -dc | tar -tf -` rc 0/0; all 7 extracted files byte-match the repo.
- **After re-download from GCS:** `sha256sum -c` OK on the GCS sidecar; `zstd -dc | tar -tf -` rc 0/0; `cmp` against the local build OK.
- **Rules followed:** no `2>&1` was piped into `zstd` or `tar`. Every GCS call went through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
- **Backups:** the pre-edit launcher and test are at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/venvfix_backup/*.prev_venvfix`.
