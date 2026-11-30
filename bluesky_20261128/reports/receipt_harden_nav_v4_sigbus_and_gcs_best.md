# Receipt: SIGBUS-proof Nav VLA v4 + mid-run GCS `best_bundle/` sync (2026-11-30)

Lane `spatial_v2_v11/harden_nav_v4_sigbus_and_gcs_best`. Work tree `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/` (trinity-2-18).

## Result

- **New live v4 code tar:** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst`, **173,870 B**, sha256 **`1e7a0546cd99c1132a5f8ee987a4be51c291f1f74230573d6f21da5eac596d8d`**, uploaded 2026-11-30T13:59:59Z. The same 31 members as audit-7, owner 0/0, no `__pycache__`/`.pyc`. A repack produced the same sha256.
- **Backup:** the previous live tar (`654f3832…3e15`, the audit-7 tar, 168,800 B) and its `.sha256` are now at `.prev_sigbus`, both copied with `--no-clobber`.
- **Tests:** all five nav test files pass on trinity-2-28 (CPU only, `CUDA_VISIBLE_DEVICES=""`, torch 2.11.0+cpu):
  - **90/90 in p1cpu** (transformers 5.12.1, 736 s).
  - **90/90 in tf530** (transformers 5.3.0, 733 s).
  - Audit-7 ran 86 tests; this change adds 4. `bash -n` returns 0 for all 3 launchers.
- **Untouched:** `nav_e2e_code_v3_fsdp2.tar.zst` is still 134,262 B with timestamp 2026-11-30T05:59:32Z. `r2rce_g4_split_manifest.json` still has sha256 `f164d97d…0b9dd9`, in both the work tree and the packed copy.

## Changes

| File | Change |
|---|---|
| `train_nav_vla.py` | `configure_crash_diagnostics_and_sharing(num_workers)` runs first in `main()`. It enables `faulthandler.enable(all_threads=True)`, falling back to `sys.__stderr__` when stderr has no fd. When `num_workers > 0` it also calls `torch.multiprocessing.set_sharing_strategy("file_system")`. `train_start` and `run_summary.json` record the result as `crash_and_sharing`. |
| `train_nav_vla.py` | New flags: `--gcs-best-dst` (default `None`) and `--gcs-best-timeout-s` (default 300). On rank 0, `export_best_bundle` calls `gcs_sync_best_bundle` right after `write_best_bundle_ready` and before the post-export `dist.barrier()`. |
| `train_nav_vla.py` | Upload order: (1) a WRITING marker onto `<dst>/BEST_BUNDLE_READY.json`, so a consumer never pairs an older READY marker with half-replaced blobs; (2) every file the local READY marker lists, in one `gcloud storage cp`; (3) `cp -r` for each subdirectory (`tokenizer/`); (4) the READY marker itself, **last**. |
| `train_nav_vla.py` | After the bundle upload, the `{"event":"best_bundle_gcs_sync","step","dst","ok","elapsed_s",…}` event goes to stdout and `metrics.jsonl`. `metrics.jsonl` is then copied to `<dst parent>/metrics_live.jsonl`. |
| `train_nav_vla.py` | Failure handling: every call runs in its own process group and is killed with `SIGKILL` on timeout. The bundle steps share one 300 s budget, and the metrics copy has its own 60 s budget. Any error prints `[WARN]` and training continues; the sync never raises and never deletes. `GCLOUD_BIN` (default `gcloud`, split with shlex) selects the binary. |
| `train_nav_vla.py` | `disk_free_gib` (`/dev/shm`, `/tmp`) is logged in `train_start` and in every `val` record. `run_summary.json` gains `gcs_best_dst` and `gcs_best_syncs`. |
| `orchard_train_nav_vla.sh`, `orchard_nav_s2_launch.sh` | Startup runs `df -h /dev/shm /tmp`. Under `NAV_RECIPE=v4`: `NUM_WORKERS` defaults to 0 and the launcher passes `--num-workers 0`; it passes `--gcs-best-dst "${GCS_DST}/best_bundle"` unless `SKIP_GCS_UPLOAD=1`. The v3 command line is unchanged unless `NUM_WORKERS` is set explicitly, and a non-integer `NUM_WORKERS` exits with code 2. The end-of-run upload keeps its fail-closed behavior. |
| `test_nav_v4_stop_fix.py` | Section 12 adds 4 tests (below). |

**New tests**, all using a fake `gcloud` injected through `GCLOUD_BIN`. The fake logs every argv and copies into a local "bucket":

1. `test_faulthandler_enabled_and_file_system_sharing_only_with_workers`: `faulthandler.is_enabled()`. With 0 workers the sharing strategy is untouched; with 2 workers it is `file_system`.
2. `test_gcs_best_sync_ready_last_metrics_live_and_fail_soft`:
   - Order is WRITING first, all listed files and `tokenizer/` next, READY strictly last.
   - The remote bundle byte-matches the local one, and `metrics_live.jsonl` holds the event.
   - Every call is `storage cp` with no delete/move flag.
   - A failure on the weights call returns `ok=False`, the local READY marker is never uploaded, and the remote marker stays WRITING.
   - A hung gcloud is killed at a 2 s budget.
   - A missing binary fails soft.
   - A local WRITING marker is never uploaded.
3. `test_train_cli_fsdp2_2rank_gcs_best_sync_and_transient_failure`, a real 2-rank gloo FSDP2 CLI run:
   - Healthy GCS: one WRITING→READY sequence per new best, and the final remote bundle equals the local `best_bundle/`.
   - Transient failure (first gcloud call fails) with `--num-workers 2`: training completes, the first sync reports `ok=False` with a `[WARN]`, the remaining syncs report `ok=True`, and the sharing strategy is `file_system`.
4. `test_training_launchers_v4_num_workers_zero_and_gcs_best_dst_wiring`, for both launchers:
   - v4 passes `--num-workers 0` and `--gcs-best-dst gs://…/<RUN_ID>/best_bundle`.
   - An explicit `GCS_DST` or `NUM_WORKERS` overrides the defaults.
   - `SKIP_GCS_UPLOAD=1` and v3 omit `--gcs-best-dst`; v3 also omits `--num-workers`.
   - A bad `NUM_WORKERS` exits with code 2.

## Locations

- Diffs against the pre-change files: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_v4_sigbus/diffs/`. The pre-change copies are in `/scratch/jjyeung/nav_v4_sigbus_tests_20261130/orig/` on trinity-2-18.
- Pack and upload scripts and logs: `stage/nav_code_v4_sigbus/{pack.sh,upload_verify.sh,upload_verify.log,members_v4_sigbus.txt}`.
- Re-download check (`/tmp/verify_nav_v4_sigbus_code/` on trinity-2-18):
  - `sha256sum -c` OK.
  - `zstd -dc | tar -tf -` rc 0 0.
  - The member list equals the pack list.
  - **27/27 files byte-match** the work tree.
- Test runs: `/scratch/jjyeung/nav_v4_sigbus_tests_20261130/iter1/` on trinity-2-28. The tested tree's `md5.txt` equals the work tree's. The tree reuses the audit-7 `spatial_v2/` package. Copies of the test logs are in `stage/nav_code_v4_sigbus/evidence/`.

## Risks and notes

- **`file_system` does not keep data out of `/dev/shm`.** It still allocates shared memory there; it only avoids holding one fd per shared tensor. The fix that actually uses no `/dev/shm` is `num_workers=0`, now the v4 default. NCCL can also use `/dev/shm` for its intra-node SHM transport. H100 NVLink normally takes the P2P path instead, so I did not set `NCCL_SHM_DISABLE`; consider it if a SIGBUS recurs with `num_workers=0`.
- **Barrier time budget.** Under NCCL's default 10-minute timeout, the other ranks wait at the barrier for at most about 300 s + 60 s plus the existing export time. A 9B bf16 bundle (about 18 GB) needs at least 60 MB/s to finish inside the 300 s budget. If it does not finish, the sync fails soft: the remote marker stays WRITING, and the end-of-run upload still publishes the bundle.
- **`metrics_live.jsonl` lags one validation.** The copy happens before the current `val` record is appended, so it lacks that record. The bundle's `best_val.json` holds the best step's metrics.
- **No cross-check yet.** No other agent has reviewed this build; the orchestrator decides whether to run one.
- **Leftover poll task.** The ssh session that started the test run hit the 10-minute background limit and was stopped. The remote `nohup` run was unaffected and finished.
