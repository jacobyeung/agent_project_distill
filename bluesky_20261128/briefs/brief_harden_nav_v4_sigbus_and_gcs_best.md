# Lane: `spatial_v2_v11/harden_nav_v4_sigbus_and_gcs_best` — SIGBUS-Proof Nav VLA v4 (`num_workers=0`/`file_system`, `faulthandler`, Immediate Mid-Run GCS `best_bundle/` Sync)

## Context
Orchard `N0_v4` (`JOB 177653`, `orchard-community-1`) validated our v4 recipe cleanly through 7 held-out `train_cal_dev` passes (`0.930` near-1m STOP AUROC, `75.3%` move3 acc, `best_bundle/` at step 1,500), then died at step `1,902/2,500` with **`Signal 7 (SIGBUS)`** on a node shared with another user's vLLM job (most likely node-wide `/dev/shm` exhaustion via PyTorch `DataLoader(num_workers=2)` default `file_descriptor` sharing), losing the step-1,500 `best_bundle/` because the launcher uploaded `best_bundle/` only at job end!

Your job is to add **3 small, surgical, backward-compatible hardenings** to `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/` so NO future v4 run (`N1_v4`, `Spatial-V2 v1.1` Stage-4b, or approved `N0_v4`) can ever hit `/dev/shm` SIGBUS or lose a best checkpoint on crash/preemption:

1. **Zero-`/dev/shm` DataLoader + `faulthandler` (`train_nav_vla.py`, `orchard_train_nav_vla.sh`, `orchard_nav_s2_launch.sh`):**
   - Enable `faulthandler.enable(all_threads=True)` at the start of `train_nav_vla.py` (so any future native signal prints a C/Python stack trace!).
   - Call `torch.multiprocessing.set_sharing_strategy("file_system")` when `num_workers > 0` (avoiding `/dev/shm` `file_descriptor` exhaustion), AND default `NUM_WORKERS="${NUM_WORKERS:-0}"` under `NAV_RECIPE=v4` in `orchard_train_nav_vla.sh` and `orchard_nav_s2_launch.sh` (our 256×256 JPEG shards live cached on local NVMe `/tmp`, so `num_workers=0` costs <5 ms per 4,800 ms GPU step while using **ZERO `/dev/shm`** and zero worker forks!).
   - Log `df -h /dev/shm /tmp` in `orchard_train_nav_vla.sh` and `orchard_nav_s2_launch.sh` at startup and inside the 60-second log mirror/heartbeat if cheap (or at startup + on each validation).

2. **Immediate Mid-Run GCS Sync of `best_bundle/` on Every New Best Export (`train_nav_vla.py`, `orchard_train_nav_vla.sh`, `orchard_nav_s2_launch.sh`):**
   - Add optional `--gcs-best-dst` CLI flag to `train_nav_vla.py` (default `None`; when `NAV_RECIPE=v4` and `GCS_DST` is set, both training launchers pass `--gcs-best-dst "${GCS_DST}/best_bundle"` unless `SKIP_GCS_UPLOAD=1`!).
   - On rank 0 ONLY, right AFTER `export_best_bundle` writes and verifies `BEST_BUNDLE_READY.json` (and BEFORE the post-validation `dist.barrier()`, with generous timeout / note our existing NCCL/Gloo barrier handles a ~30–60 s upload easily, and wrap with a 300 s subprocess timeout so a stuck GCS call can NEVER stall training!):
     - Upload all files listed in `BEST_BUNDLE_READY.json` (weights, configs, manifests, tokenizer subdir if present, `best_val.json`) via `gcloud storage cp` (NEVER any delete/rm flag!), then upload **`BEST_BUNDLE_READY.json` LAST** so any consumer checking GCS `BEST_BUNDLE_READY.json` knows all weight/config blobs already landed!
     - Also upload `metrics.jsonl` to `${GCS_DST_PARENT}/metrics_live.jsonl` (fail-soft warning on transient mid-run GCS error so training continues cleanly, while end-of-run launcher upload remains 100% fail-closed!).
     - Log `{"event": "best_bundle_gcs_sync", "step": step, "dst": dst, "ok": bool, "elapsed_s": ...}` to stdout and `metrics.jsonl`!
     - Respect `GCLOUD_BIN` env var (default `"gcloud"`) so unit tests can inject a fake `gcloud` stub cleanly!

3. **Targeted Tests, Dual-Env Verification & GCS Upload (`nav_e2e_code_v4_fsdp2.tar.zst`):**
   - Add targeted unit tests in `test_nav_v4_stop_fix.py` verifying:
     - `faulthandler.is_enabled()` and `file_system` sharing strategy when `num_workers > 0`.
     - Mid-run `--gcs-best-dst` uploads all `best_bundle/` files with **`BEST_BUNDLE_READY.json` strictly LAST**, uploads `metrics_live.jsonl`, uses ZERO deletion flags, fails soft on a simulated transient GCS failure without crashing training, and works cleanly in a 2-rank gloo FSDP2 CLI run!
     - Both training launchers under `NAV_RECIPE=v4` pass `--num-workers 0` and `--gcs-best-dst "${GCS_DST}/best_bundle"` (and omit `--gcs-best-dst` when `SKIP_GCS_UPLOAD=1` or `NAV_RECIPE=v3`).
   - Run `bash -n` on all 3 launchers.
   - Run ALL FIVE test files (`test_nav_e2e.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`, `test_nav_eval_orchard.py`, `test_nav_v4_stop_fix.py`) on `trinity-2-28` (CPU ONLY, `CUDA_VISIBLE_DEVICES=""`) in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0), staged under `/scratch/jjyeung/nav_v4_sigbus_tests_20261130/`.
   - Pack deterministically (`--numeric-owner --owner=0 --group=0`, NO `__pycache__` / `.pyc` / backups) into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_v4_sigbus/nav_e2e_code_v4_fsdp2.tar.zst` + `.sha256` (NEVER pipe `2>&1` into `zstd`/`tar`!).
   - Back up live `nav_e2e_code_v4_fsdp2.tar.zst` (+ `.sha256`) on GCS to `.prev_sigbus` (`--no-clobber`), upload the new `nav_e2e_code_v4_fsdp2.tar.zst` + `.sha256` single-stream via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, re-download to `/tmp/verify_nav_v4_sigbus_code/`, verify `sha256sum -c`, `zstd -dc | tar -tf -`, and byte-match all extracted files against `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`.
   - Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_harden_nav_v4_sigbus_and_gcs_best.md` with exact new `sha256` and test counts, and return a concise `<= 12`-line summary.

## Hard Constraints
- **DO NOT touch `nav_e2e_code_v3_fsdp2.tar.zst` or `manifests/r2rce_g4_split_manifest.json`!**
- **ZERO deletions (`rm`, `rmdir`, `unlink`, `shutil.rmtree`, `Path.unlink`, `os.remove`, `git clean`)** anywhere, and do NOT put deletion command tokens inside shell grep strings (avoids `rm_guard` false positives)!
- **ZERO Git commands, ZERO Slurm submissions, ZERO GPU usage (`CUDA_VISIBLE_DEVICES=""` always).**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`** for GCS commands.
