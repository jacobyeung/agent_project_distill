# Brief: Build & Stage Portable Orchard `4× H100` Closed-Loop Habitat R2R-CE Eval (`eval_nav_closed_loop.py` + `orchard_eval_nav_launch.sh` + `eval_assets`)

## Context
Official Stage-4b R2R-CE `N0` (`JOB 177444`, 2,500 steps) is running cleanly on Orchard `4× H100` (ETA ~23:05 EST), followed by `N1` (`2,500` steps) and `Spatial-V2 v1.1` Stage-4b. All 8 GPUs on `trinity-2-28` are occupied by another user (`mgaur`, untouched), while `trinity-2-18` has 12 GB 3080 Tis.
Meanwhile, the complete `val_unseen` closed-loop Habitat eval assets on `trinity-2-28:/scratch` are tiny (`~1.4 GB` compressed total):
- 11 MP3D `val_unseen` scenes (`2azQ1b91cZZ`, `8194nk5LbLH`, `EU6Fwq7SyZv`, `QUCTc6BB5sX`, `TbHJrupSAjP`, `X7HyMhZNoso`, `Z6MFQCViBuw`, `oLBMNvg9in8`, `pLe4wQe7qrG`, `x8F5xyUWy9e`, `zsNo4HB9uLZ`): `690 MB` uncompressed
- `refs` (`R2R_VLNCE_v1-3` + `R2R_VLNCE_v1-3_preprocessed` + `R2RIE`): `23.4 MB`; `rand100`: `1.9 MB`
- `navrun` code + `out/lists/` (excluding old eval outputs): `< 10 MB`
- `nav_habitat024` (Python 3.9 + `habitat_sim 0.2.4`): `2.1 GB` uncompressed (~`700 MB` `.tar.zst`)

Packaging these onto GCS (`gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval_assets/`) and making `eval_nav_closed_loop.py` + `orchard_eval_nav_launch.sh` 100% portable unlocks **4-GPU parallel closed-loop Habitat `val_unseen_600_s0` evaluation right on Orchard `4× H100` (~10–15 min per model!)** for `N0`, `N1`, AND `Spatial-V2 v1.1`, with zero dependence on Trinity GPUs!

## Constraints (STRICT)
- **NO file deletions** (`rm`, `rmdir`, `unlink`, `os.remove`, `shutil.rmtree`, `git clean`, etc. are strictly banned).
- **NO Git commands** (orchestrator is sole Git owner).
- **NO Slurm submissions, NO GPU usage on Trinity (`CUDA_VISIBLE_DEVICES=""` for all CPU tests; NEVER touch `mgaur`'s GPUs on `trinity-2-28`!).**
- **ZERO `/home` or `/data*` NFS IO!** Read strictly from `/scratch` on `2-28`, work in `/scratch` / `/tmp`, and keep total GCS upload strictly `< 3 GB` (well under the 30 GB limit) with single-stream upload (`CLOUDSDK_STORAGE_PROCESS_COUNT=1 CLOUDSDK_STORAGE_THREAD_COUNT=1` or rate-limited) respecting Trinity's `8 MB/s` internet cap! Wait — check `gcloud_orchard.sh`: use ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` (from `trinity-2-18`, pulling the tar from `2-28` over `.ib` compute-node pipe or `scp` between `/scratch` on `2-28` and `/scratch` on `2-18` — `.ib` compute-node pipes do NOT count against Trinity's 30 MB/s NFS cap!).
- **NEVER pipe `2>&1` into `zstd` or `tar`!** Verify every tar with `zstd -dc | tar -tf -` + re-download `sha256sum -c`.

## Exact Requirements

### Part 1: Verify `nav_habitat024` Relocatability & Build Eval Asset Tars
1. On `trinity-2-28` (CPU-only, `CUDA_VISIBLE_DEVICES=""`), inspect `/scratch/jjyeung/envs/nav_habitat024`:
   - Check whether it is conda or venv, check `ldd` on `habitat_sim/_ext/habitat_sim_bindings*.so` (verify no hardcoded missing `/scratch` or `/home` libs that break on Orchard), and test relocating a tarred copy into a DIFFERENT path (e.g. `/tmp/test_reloc_hab024`) and running:
     `LD_LIBRARY_PATH=/tmp/test_reloc_hab024/lib:$LD_LIBRARY_PATH /tmp/test_reloc_hab024/bin/python -c "import habitat_sim, numpy, scipy; print(habitat_sim.__version__)"`
   - Also check whether `habitat_sim` works cleanly with EGL on Orchard H100 (and whether `MAGNUM_LOG=quiet HABITAT_SIM_LOG=quiet` + headless EGL env vars are needed). Note: if conda prefix paths exist in `.so` RPATH, verify `LD_LIBRARY_PATH=<env>/lib` resolves them cleanly at the relocated `/tmp` path!
2. Build TWO clean, minimal archives (from `2-28:/scratch` -> `2-18:/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_eval_assets/` via compute-node `.ib` pipe or `scp` — zero NFS IO!):
   - **`r2rce_val_unseen_eval_assets.tar.zst`** containing ONLY:
     - `navrun/` (`navrun/*.py`, `configs/`, `pyproject.toml`, `out/lists/val_unseen_600_s0.json`, `out/lists/val_unseen_full_1839.json`, `out/lists/rand100*.json` if present — NO old `out/tables`, `out/rows`, or videos!)
     - `navrun_inputs/refs/` (`R2R_VLNCE_v1-3`, `R2R_VLNCE_v1-3_preprocessed`, `R2RIE_CE_1_3_v1` if small)
     - `navrun_inputs/rand100/`
     - `navrun_inputs/scenes/mp3d/<scene>/` for ONLY the 11 `val_unseen` scenes (`2azQ1b91cZZ`, `8194nk5LbLH`, `EU6Fwq7SyZv`, `QUCTc6BB5sX`, `TbHJrupSAjP`, `X7HyMhZNoso`, `Z6MFQCViBuw`, `oLBMNvg9in8`, `pLe4wQe7qrG`, `x8F5xyUWy9e`, `zsNo4HB9uLZ`)!
   - **`nav_habitat024_env.tar.zst`** containing the relocated-tested `nav_habitat024` env (excluding `__pycache__` / `pkgs` caches if any).
   - Verify BOTH archives with `zstd -dc | tar -tf -` (rc 0) and confirm combined size is `< 2.5 GB`.
   - Upload BOTH (+ `.sha256` sidecars) to `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval_assets/` using `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` (throttled `<= 8 MB/s` or single-stream) and verify re-download `sha256sum -c` on the `.sha256` + `gcloud storage ls -l` byte match!

### Part 2: Make `eval_nav_closed_loop.py` + `nav_policy_worker.py` Portable & 4-GPU Shardable (`/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`)
1. **`eval_nav_closed_loop.py`:**
   - Remove hardcoded `trinity-2-28` assumptions:
     - Resolve `NAVRUN_ROOT` from `--navrun-root` / `os.environ.get("NAVRUN_ROOT")` BEFORE falling back to `/scratch/jjyeung/preserved_20261128/b15_vla/navrun`.
     - Ensure `navrun/navrun/paths.py` works cleanly when `navrun` and `navrun_inputs` sit as siblings under `${STAGE_ROOT}/nav_eval_assets/` (note `paths.py` already uses `ROOT = Path(__file__).resolve().parent.parent; INPUTS = ROOT.parent / 'navrun_inputs'` — verify!).
     - Allow `--worker-python` / `--worker-pythonpath` (defaulting cleanly when unset), `--shm-dir` (defaulting to `/dev/shm` or `${TMPDIR}` so parallel workers never collide on RGB buffer filenames!), and `--ready-marker-file` (so 4 parallel workers serialize cold-loads cleanly on Orchard, bounding host RSS!).
     - Add `--worker-idx` / `--num-workers` (disjoint episode sharding `episodes[worker_idx::num_workers]`, writing `w{idx}_episodes.jsonl` + `w{idx}_meta.json`) AND `--merge-only` (strict completeness + zero duplicate `episode_id` check + pooled scene-clustered bootstrap 95% CIs across all 600 episodes + pooled batch-1 p50/p95 ms latency + `summary.json`!).
     - Register a `SIGTERM` handler raising `SystemExit(143)` so `finally` cleanly closes the `nav_policy_worker.py` subprocess!
     - Keep single-worker (`--num-workers 1`) default 100% backward-compatible!
   - Also check `nav_policy_worker.py`: confirm it cleanly loads BOTH FSDP2 `N0`/`N1` `final_bundle/` (`policy_weights.safetensors` + `policy_config.json`) AND `Spatial-V2` Stage-4b `final_bundle/` (`nav_bridge_config.json` + `model_consolidated.safetensors` + `nav_head.safetensors`), records `da3_metric_exported=false` (for V2) and `72/72` FP32 GDN, runs an untimed startup warmup or logs finite latencies, and fails closed if any action/logit is non-finite!

### Part 3: Create `work_nav_e2e_vla/orchard_eval_nav_launch.sh` & Wire `eval_nav` in `spatial_v2/orchard_submit_gcs.sh`
1. Create `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/orchard_eval_nav_launch.sh`:
   - Zero writes to `/project` or `/home` (all caches, `CLOUDSDK_CONFIG`, `HOME`, `XDG_*`, `TMPDIR`, `TRITON_CACHE_DIR`, `MPLCONFIGDIR` on `/tmp`, live GCS log mirror via `/proc/${ORCH_MAIN_PID}/fd/{1,2}`, `PYTHONDONTWRITEBYTECODE=1`).
   - Stages `r2rce_val_unseen_eval_assets.tar.zst` (+ `.sha256` verify), `nav_habitat024_env.tar.zst` (+ `.sha256` verify), `GCS_BUNDLE_URI` (either `N0`/`N1` `final_bundle` or `Spatial-V2` `final_bundle`, byte-verified against `gcloud storage du -s`), and DA3 src/deps when the bundle is `spatial_v2` (`nav_bridge_config.json` present!).
   - Runs an upfront `nav_habitat024` import preflight (`habitat_sim`, `navrun`) + `e_sv` worker import preflight BEFORE pulling the large model bundle!
   - Supports `EVAL_WORKERS` (`1` default for quick smokes; `4` for full `val_unseen_600_s0` 4-GPU parallel eval with ready-marker serialized cold loads, `CUDA_VISIBLE_DEVICES=${w}` for both Habitat EGL GPU and policy worker GPU!), `SPLIT` (`val_unseen_600_s0` default), `MAX_EPISODES` (`0` = all 600; e.g. `4` for a 2-min smoke!), and fail-closed GCS upload of `summary.json`, `episodes.jsonl`, and `eval_meta.json`!
2. Wire `eval_nav)` into `/scratch/jjyeung/repo_distill_push/spatial_v2/orchard_submit_gcs.sh` (`REL="work_nav_e2e_vla/orchard_eval_nav_launch.sh"`, `TAR="${NAV_TAR}"`, `EXTRA_TAR_DEFAULT="${S2_TAR}"`, `--gpus-per-node=4 --cpus-per-task=32 --time=04:00:00`).

### Part 4: Dual-Env Tests, Code Tar Repack & Receipt
1. Add targeted unit tests in `work_nav_e2e_vla/test_nav_e2e.py` (or `test_nav_eval_orchard.py`) covering:
   - Multi-worker sharding + `--merge-only` completeness/dedup + scene-clustered bootstrap CIs.
   - `SIGTERM` cleanup of worker subprocess.
   - `orchard_eval_nav_launch.sh` (`bash -n` + sandboxed dry-run with fake `gcloud` and fake `nav_habitat024`/`e_sv` pythons, testing `EVAL_WORKERS=2` ready-marker stagger and fail-closed abort).
   - `orchard_submit_gcs.sh` `ORCH_SUBMIT_DRY_RUN=1 eval_nav` check.
2. Run ALL nav tests (`test_nav_e2e.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py` + new tests) in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0) on `trinity-2-28` (CPU-only, fresh temp copy).
3. Repack, backup previous as `.prev_evalhab`, upload, and verify (`zstd -dc | tar -tf -` + re-download `sha256sum -c`) `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst` (+ `.sha256`). Note: `JOB 177444` (`N0`) is already well past code staging, so updating `nav_e2e_code_v3_fsdp2.tar.zst` is 100% safe!
4. Write concise receipt `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_build_orchard_nav_habitat_eval.md` with exact sizes/sha256s of `r2rce_val_unseen_eval_assets.tar.zst`, `nav_habitat024_env.tar.zst`, `nav_e2e_code_v3_fsdp2.tar.zst`, dual-env test counts, and the exact command for a 2-min 4-episode Orchard Habitat smoke on `nav_e2e_N0_10pct_s17_k2500`!
