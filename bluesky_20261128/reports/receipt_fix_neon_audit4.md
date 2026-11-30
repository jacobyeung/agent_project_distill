# Receipt: Neon Audit #4 remediation (`audit_libero_4gpu_eval_neon.md`, 4 P1s), 2026-11-30

**Verdict:** all 4 P1s are fixed. `test_vla_libero_s2.py` passes **30/30 in `p1cpu`** (transformers 5.12.1) and **30/30 in `tf530`** (transformers 5.3.0) on trinity-2-28 (CPU only, torch 2.11.0+cpu, fresh tree). `bash -n` on the launcher returns rc 0. The new code tar is uploaded and verified, sha256 **`a89f2e0f7a40b8c7c3e1df35841a30d567dcdeebbc15fdf154a768eac19a9a62`**. No Git, Slurm, GPU or deletion.

The edits are in `trinity-2-18:/scratch/jjyeung/repo_distill_push/work_vla_libero_s2/`, in `eval_spatial_v2_libero.py`, `orchard_vla_libero_s2_launch.sh` and `test_vla_libero_s2.py`. `spatial_v2/` is untouched. The pre-edit copies are in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/fix_audit4_backup/`. The 2-18 and 2-28 trees are md5-identical (`/scratch/jjyeung/fix_neon_audit4_20261130/md5_2_{18,28}.txt`).

## Fixes
- **P1-1, SIGTERM cleanup:**
  - `main()` installs a SIGTERM handler that raises `SystemExit(143)` once. It runs only in the main thread, and the previous handler is restored on return.
  - Policy construction moved inside `try/finally: policy.close()`.
  - `RemoteSpatialV2LiberoPolicy.__init__` also calls `close()` if the wait for `ready` raises. This covers a SIGTERM that arrives during the 2–4 min cold load.
  - After a SIGTERM, `close()` waits `SIGTERM_QUIT_GRACE_S = 5 s` (normally 60 s) after `quit`, then terminates the worker, then kills it.
  - Launcher `run_eval_cell()`: every stagger poll reaps all launched workers. On a non-zero exit it stops launching, sends TERM to the siblings, waits for them, and exits fatal (`… (launched k of N) and skipped --merge-only`).
- **P1-2, resume bundle guard:** `_load_worker_meta()` raises `RuntimeError` in two cases:
  - the resolved `prev['bundle_dir']` differs from the current bundle;
  - the meta's `episode_keys_sha256` (top level, else `libero_binding`) differs from the current one.

  Worker metas now also store a top-level `episode_keys_sha256` and `smoke_caps`. The `--merge-only` bundle check now compares resolved paths.
- **P1-3, serialized cold loads:**
  - New `--ready-marker-file`. The client writes it atomically (`pid`, `worker`, `workers`, `utc`, `warmup`) after policy init and warmup, before any MuJoCo env is built.
  - New launcher setting `EVAL_WORKER_STAGGER_MODE=ready|sleep|none`. The default is `ready` when `EVAL_WORKER_STAGGER_S=0` and `sleep` when it is above 0.
  - In ready mode, worker w+1 starts only after worker w's marker exists in a fresh per-cell `${WORK_ROOT}/eval_ready/cell.XXXXXX/`.
  - Workers are polled every `EVAL_WORKER_POLL_S`. If worker w dies non-zero first, the launcher aborts at once.
  - `EVAL_WORKER_READY_TIMEOUT_S` (default 600) only guards against a hang. When it expires, the launcher logs a warning and launches the next worker rather than failing the job. The same happens if worker w exits 0 without writing a marker.
  - Fixed `EVAL_WORKER_STAGGER_S>0` sleeps still work and now also abort early.
  - Bad mode, timeout or stagger values fail closed before any eval call.
- **P1-4, `--merge-only` smoke caps:** every worker meta's `smoke_caps` must equal this call's `{max_tasks, max_episodes_per_task}`. A missing `smoke_caps` (older metas) also fails closed.

## New tests (`test_vla_libero_s2.py`, 30 tests total)
- **`test_sigterm_closes_policy_worker_subprocess_during_cold_load_and_after_ready`** uses a real client subprocess and a fake e_sv worker:
  - Cold-load hang: rc 143 and the worker is terminated.
  - Ready worker blocked on a predict: rc 143, the worker receives `quit`, and the worker pid is gone.
- **`test_resume_fails_closed_on_bundle_or_episode_set_change_and_merge_only_checks_smoke_caps`:**
  - Resuming with Bundle B, or with other caps, raises, and the rows and meta stay untouched.
  - An equivalent `x/../bundle_a` path resumes.
  - The ready marker exists before the first env is built.
  - `--merge-only` raises with no caps, with partial caps, and with legacy metas. With exact caps it merges to 6/6 complete.
- **`test_orchard_launcher_ready_marker_serializes_cold_loads_and_aborts_early_on_worker_crash`:**
  - Log order is CALL w0 < READY w0 < CALL w1 < merge for both cells, with a fresh marker dir per cell.
  - When w0 crashes, there is no w1 and no merge. The launcher fails in under 25 s in both ready mode (600 s timeout) and sleep mode (`EVAL_WORKER_STAGGER_S=30`).
  - When w1 crashes, w0 is terminated.
  - With no marker, the launcher warns and the run completes.
  - Bad settings fail closed.
- The fake e_lb in the existing EVAL_WORKERS launcher test now writes the ready marker. All its earlier assertions hold.

## Tests and tar
| check | p1cpu (5.12.1) | tf530 (5.3.0) |
|---|---|---|
| `test_vla_libero_s2.py` | 30 passed (104.7 s) | 30 passed (103.9 s) |
| `bash -n orchard_vla_libero_s2_launch.sh` | rc 0 | |

- Logs: `2-28:/scratch/jjyeung/fix_neon_audit4_20261130/run1/{p1cpu,tf530,bash_n}.log`.
- `gs://cmu-gpucloud-jjyeung/vla_libero/code/vla_libero_s2_code_v1.tar.zst` (+ `.sha256`): 93,961 bytes. The tar keeps the same 7 members in the same order; only the 3 edited files were refreshed.
  - **New sha256:** `a89f2e0f7a40b8c7c3e1df35841a30d567dcdeebbc15fdf154a768eac19a9a62`
  - **Previous object:** kept as `.prev_audit4` (+ `.sha256.prev_audit4`), sha256 `196d64acdd13741060cd9f8db3ca37b78d8b1a76fef40ef963a21f4b6fc4bd45`. The backup's hash was re-checked.
- Before upload:
  - The live object was confirmed to equal the repack base, and to equal the pre-edit backup files.
  - No `.prev_audit4` existed yet.
- Local build: `sha256sum -c` OK, `zstd -dc | tar -tf -` rc 0/0, and the extracted 7/7 files byte-match the repo.
- After re-download from GCS: `sha256sum -c` OK, `cmp` with the local build matched, and `zstd -dc | tar -tf -` rc 0/0.
- No `2>&1` was piped into zstd or tar. All GCS calls went through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
- Work files: `trinity-2-18:/scratch/jjyeung/fix_neon_audit4_20261130/{scripts/repack.py,tars/{cur,new,xcheck,verify},tars/upload.log,repack_report.json}`.

## Not changed
- The audit's minor item P1-4a is untouched: a resume skips malformed JSONL lines while the strict merge raises on them. The brief limited P1-4 to the smoke_caps check.
- The `del sd` change in `spatial_v2/train_stage2.py` was not made, because `spatial_v2/` was out of scope. The ready-marker serialization bounds the concurrent load peak instead.
