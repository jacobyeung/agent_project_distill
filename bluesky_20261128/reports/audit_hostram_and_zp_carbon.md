# Hostile Pre-Launch Audit: Stage-2 Host-RAM (`#27`), Zero-`/project`-Write Orchard Launchers (`#30`), Nav `transformers 5.3.0` (`#29`)

## Summary Verdict

| Component | Verdict | Summary |
|---|---|---|
| **1. Stage-2 Host-RAM OOM Fix (`#27`)**<br>`spatial_v2/train_stage2.py`, `spatial_v2/tests/test_spatial_v2_v1.py` | **`CONDITIONAL`** | **0 P0, 2 P1.** Safe for canonical Orchard launches (`SAVE_EVERY=0`, `SKIP_FINAL_SAVE=1`, verified at 51.8 GiB peak cgroup across 4x H100). Enabling periodic/final `.pt` checkpoints (`SAVE_EVERY > 0` or `SKIP_FINAL_SAVE=0`) exposes an unsynchronized Rank-0 gather/save/upload without `dist.barrier()` or `malloc_trim(0)`. |
| **2. Zero-`/project`-Write Orchard Launchers + Submit Helper (`#30`)**<br>`spatial_v2/orchard_submit_gcs.sh` + 6 launchers | **`FAIL`** | **4 P0, 5 P1.** `stage2`, `stage3`, `eval_qa`, and `train_nav` (`N0`/`N1`) have **0 P0s** (`CONDITIONAL`). `nav_s2`, `train_nav V2`, and `vla_libero_s2` **will fail on Orchard** due to missing `depth_anything_3`/`addict` staging, missing `spatial_v2` code archive + unpinned `python3` in `vla_libero_s2`, unredirected `~/.libero` writes/suite-path clobbering on full `/home`, and `|| true` swallowing GCS upload errors on ephemeral `/tmp`. |
| **3. Nav `transformers 5.3.0` Compat Fix (`#29`)**<br>`work_nav_e2e_vla/nav_policy.py` | **`CONDITIONAL`** | **0 P0, 2 P1.** `transformers==5.3.0` mask/config/layer-kwarg shims and 72/72 `GatedDeltaNet` FP32 protections pass on `train_nav_vla.py` (`N0`/`N1`/`V2`). Two latent P1 defects remain in `Qwen35NavPolicy`: broken symbol/tokenizer paths in `from_backbone(backbone_type="spatial_v2")` and unprotected `rotary_emb.inv_freq` buffers under `.bfloat16()` / `.to(dtype=torch.bfloat16)`. |

---

## P0 Findings

### P0-1. `nav_s2`, `train_nav V2`, and `vla_libero_s2` omit `da3_src.tar.zst` (`depth_anything_3`) and `da3_deps.tar.zst` (`addict`) staging
- **Locations:** `work_nav_e2e_vla/orchard_nav_s2_launch.sh:191-193`, `work_nav_e2e_vla/orchard_train_nav_vla.sh:210-221, 292-297`, `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh:151-153` (cf. `spatial_v2/arm_c_loader.py:41-46, 282` and `spatial_v2/stage2_model.py:1158`).
- **Failure mechanism:** Instantiating any real (`tiny=False`) `SpatialV2Stage2Model`—even with `skip_pretrained_load=True` when cold-loading a sealed Stage-2 bundle—constructs `ArmCPretrainedTrunk`, which calls `_import_da3_builder()` (`spatial_v2/arm_c_loader.py:282`) and imports `addict` and `depth_anything_3.cfg`. Neither package is installed in Orchard's `/project/community/jjyeung/45e92888780e/envs/e_sv` environment (which is why `spatial_v2/orchard_{stage2,stage3,eval_qa}_launch.sh` explicitly stage `da3_src.tar.zst` and `da3_deps.tar.zst` onto `PYTHONPATH`). Note that `orchard_train_nav_vla.sh:215-221` passes its upfront preflight because `_import_da3_builder()` is lazy, so the job stages ~50 GB of shards/bundles before crashing with `ImportError: Cannot import depth_anything_3 or addict`.
- **Trigger condition:** Every Orchard launch of `orchard_nav_s2_launch.sh`, `orchard_train_nav_vla.sh` with `ARM=V2`, or `orchard_vla_libero_s2_launch.sh` (`SYNTHETIC_SMOKE=0`).

### P0-2. `vla_libero_s2` lacks `spatial_v2` code staging in `orchard_submit_gcs.sh` and falls back to bare system `python3`
- **Locations:** `spatial_v2/orchard_submit_gcs.sh:44`, `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh:150-153` (cf. `work_vla_libero_s2/train_spatial_v2_libero.py:55`).
- **Failure mechanism:**
  1. `orchard_submit_gcs.sh:44` sets `TAR="${VLA_TAR}"` (`vla_libero_s2_code_v1.tar.zst`, containing only `work_vla_libero_s2/*`) with `EXTRA_TAR_DEFAULT=""` (unlike `nav_s2` on `line 45`, which sets `EXTRA_TAR_DEFAULT="${S2_TAR}"`). On the compute node, `${W}/code/spatial_v2` does not exist, so `from spatial_v2.train_stage2 import cold_load_consolidated_bundle` (`train_spatial_v2_libero.py:55`) raises `ModuleNotFoundError: No module named 'spatial_v2'`.
  2. `orchard_vla_libero_s2_launch.sh:150` sets `PYTHON_BIN="${PYTHON_BIN:-$(command -v python3)}"` without prepending `/project/community/jjyeung/45e92888780e/envs/e_sv/bin` (unlike the other 5 launchers), resolving to system `/usr/bin/python3` unless `PYTHON_BIN` is manually exported by the caller.
- **Trigger condition:** Submitting `spatial_v2/orchard_submit_gcs.sh vla_libero_s2` with documented defaults.

### P0-3. `orchard_vla_libero_s2_launch.sh` leaves `LIBERO_CONFIG_PATH` on `~/.libero` (`/home`), causing quota failure or cross-suite BDDL/init-state contamination
- **Locations:** `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh:66-86, 236-253`, `work_vla_libero_s2/eval_spatial_v2_libero.py:676-677, 714`.
- **Failure mechanism:** Line `248` sets `LIBERO_HOME="${CELL_ROOT}"`, which upstream `libero` ignores; `libero/libero/__init__.py` reads `LIBERO_CONFIG_PATH` (default `~/.libero` on 99%-full, quota-exhausted `/home`). When `~/.libero/config.yaml` is missing, `from libero.libero import benchmark, get_libero_path` (`eval_spatial_v2_libero.py:676`) attempts an interactive prompt + write to `~/.libero/config.yaml` and crashes (`EOFError` / `OSError`). When `~/.libero/config.yaml` already exists on `/home`, `get_libero_path("bddl_files")` and `get_libero_path("init_states")` return that single static `/home` path across both loop iterations (`libero_spatial` under `LIBERO_MASTER_ROOT` and `plus_camera` under `LIBERO_PLUS_ROOT`), evaluating one of the two suites against the wrong installation's assets or failing missing-file lookup.
- **Trigger condition:** Any `orchard_vla_libero_s2_launch.sh` run with rollout evaluation enabled (`RUN_EVAL=1`, the default at `line 50`) and `SYNTHETIC_SMOKE=0`.

### P0-4. `orchard_vla_libero_s2_launch.sh` swallows GCS upload failures (`|| true`) while all artifacts reside solely on ephemeral `/tmp`
- **Locations:** `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh:208-211, 260`.
- **Failure mechanism:** Training summaries, `vla_consolidated_bundle`, and rollout `eval` outputs are written exclusively to `/tmp/vla_libero_s2_${JOB_TAG}` and uploaded with `gcloud storage cp ... || true`, with no post-upload `gcloud storage ls` check. Any GCS auth, quota, or transient network error is silently ignored, the script exits `0`, and Slurm wipes `/tmp`—permanently losing the trained model and evaluation results.
- **Trigger condition:** Any transient `gcloud storage cp` failure at the end of `vla_libero_s2` training or evaluation.

---

## P1 Findings

### P1-1. `save_stage2_checkpoint` lacks a post-save `dist.barrier()` and `malloc_trim(0)` after gathering ~41–113 GiB onto Rank 0 CPU
- **Locations:** `spatial_v2/train_stage2.py:821-896` (called at `1774-1785` and `1788-1800`; cf. `sync_checkpoint_to_gcs` at `437-448`).
- **Failure mechanism:** Under FSDP2, `_gather_full_state_dict` (`821`) materializes ~41 GiB of FP32 tensors on Rank 0 CPU (plus ~72 GiB if `--save-optimizer` is passed at `825-830`). Ranks `1..3` return immediately at `line 833` (`if is_dist and rank != 0: return`) with no `dist.barrier()`, advancing directly into the next step's FSDP2 collective while Rank 0 serializes `payload` (`892`) and—if `--gcs-sync-uri` is set—synchronously uploads 41–113 GiB via `gcloud storage cp` (`894-895`). Slow disk/GCS I/O risks tripping the NCCL collective timeout on Ranks `1..3`, and omitting `del full_sd, payload; gc.collect(); _malloc_trim()` leaves Rank 0's glibc heap elevated across subsequent DataLoader rollovers.
- **Trigger condition:** Setting `SAVE_EVERY > 0` or `SKIP_FINAL_SAVE=0` (canonical `orchard_stage2_launch.sh:95-96` defaults to `SAVE_EVERY=0`, `SKIP_FINAL_SAVE=1`).

### P1-2. Real-data `forkserver` pickling test skips production `PreTrainedTokenizerFast`, `e05_jsonl`, `stage1b_mask_dir`, and `Dyn4DStage2Dataset`
- **Locations:** `spatial_v2/tests/test_spatial_v2_v1.py:2519-2561`.
- **Failure mechanism:** `test_s2_hostram_real_multistream_dataset_survives_forkserver_pickling` sets `e05_jsonl=None`, `stage1b_mask_dir=None`, `allow_surrogate_tokenizer=True`, and `dyn4d_ds=None` (`2531-2548`). It does not regression-test `forkserver` pickling or per-worker deserialization footprint of the Rust-backed `AutoTokenizer`, `verified_e05_v2_by_scene`, `stage1b_masks_by_cap_frame`, or `Dyn4DStage2Dataset`.
- **Trigger condition:** Any future non-picklable state introduced into `Dyn4DStage2Dataset`, `stage1b_mask_targets`, `e05` join structures, or tokenizer wrappers will pass pytest and fail only at `iter(train_loader)` on GPU nodes.

### P1-3. `orchard_nav_s2_launch.sh` and `orchard_train_nav_vla.sh` silently ignore exported `ARM`, `STEPS`, and `SEED` environment variables
- **Locations:** `work_nav_e2e_vla/orchard_nav_s2_launch.sh:23-24, 29-30`, `work_nav_e2e_vla/orchard_train_nav_vla.sh:37-39` (cf. `spatial_v2/orchard_submit_gcs.sh:15-16`).
- **Failure mechanism:** Unlike `stage2`/`stage3`/`vla_libero_s2` (`STEPS="${STEPS:-...}"`), both nav launchers bind positional arguments directly (`STEPS="${1:-2500}"`, `SEED="${2:-17}"`; and `ARM="${1:-N0}"`, `STEPS="${2:-2500}"`, `SEED="${3:-17}"`), ignoring exported env vars. Submitting `ARM=N1 STEPS=20 spatial_v2/orchard_submit_gcs.sh train_nav` (following `orchard_submit_gcs.sh:15-16`'s `[VAR=value ...launcher env...]` usage without positional args) silently trains **arm `N0` for `2500` steps** instead of `N1` for `20` steps. Furthermore, following `orchard_nav_s2_launch.sh:24`'s header literally (`sbatch orchard_nav_s2_launch.sh STEPS=2500`) passes the literal string `"STEPS=2500"` to `train_nav_vla.py --steps` and crashes `argparse`.
- **Trigger condition:** Launching `nav_s2` or `train_nav` via env vars (`ARM=... STEPS=... SEED=...`) without positional CLI arguments, or passing `KEY=VAL` positionally per `orchard_nav_s2_launch.sh:24`.

### P1-4. `orchard_submit_gcs.sh` leaves `CODE_ROOT` unset (causing redundant unverified code re-downloads) and breaks live-log paths if `SBATCH_EXTRA` overrides `-J`
- **Locations:** `spatial_v2/orchard_submit_gcs.sh:24, 54, 64-65, 85-89, 98, 103` + `spatial_v2/orchard_stage2_launch.sh:247-254`, `spatial_v2/orchard_stage3_launch.sh:217-224`, `spatial_v2/orchard_eval_qa_launch.sh:178-185`.
- **Failure mechanism:**
  1. `orchard_submit_gcs.sh` SHA-256-verifies and extracts `GCS_CODE_TAR` into `${W}/code` (`74-86`) and `exec`s `${W}/code/${ORCH_REL}` (`89`), without exporting `CODE_ROOT="${W}/code"` (or `CODE_DIR`). Consequently, `orchard_{stage2,stage3,eval_qa}_launch.sh` enter their `else` branch and re-download `GCS_CODE_TAR` a second time **without `.sha256` verification** into `${STAGE_ROOT}/code` (creating a TOCTOU window if the GCS object is overwritten mid-queue).
  2. Line `24` advertises `SBATCH_EXTRA="-J my_name ..."`, while `--output="/tmp/${LOGNAME_}_%j.out"` (`101`) uses `${LOGNAME_}`—fine unless a caller also overrides `--output` in `SBATCH_EXTRA`, in which case `ORCH_LOG_OUT` (`64`) points to a nonexistent file and live-log mirroring silently uploads nothing (`|| true` on `67-68`).
- **Trigger condition:** Every `orchard_submit_gcs.sh` submission of `stage2`, `stage3`, or `eval_qa` (for redundant unverified re-download); overriding `--output`/`--error` in `SBATCH_EXTRA` (for silent mirror loss).

### P1-5. Early fail-closed guards in `orchard_stage3_launch.sh` and `orchard_eval_qa_launch.sh` execute before the `EXIT` log-flush trap is installed
- **Locations:** `spatial_v2/orchard_stage3_launch.sh:125-135` (trap installed at `181`), `spatial_v2/orchard_eval_qa_launch.sh:71-85` (trap installed at `130`), `spatial_v2/orchard_submit_gcs.sh:88`.
- **Failure mechanism:** `orchard_submit_gcs.sh:88` clears its `EXIT` trap (`trap - EXIT`) right before `exec`ing the launcher. In `orchard_stage3_launch.sh` and `orchard_eval_qa_launch.sh`, validation checks (`EXPECTED_S2_BUNDLE_SHA256`, `GCS_BUNDLE_URI`, `BENCHMARKS`, `PYTHON_BIN`) run *before* lines `178-181` / `127-130` replace `ORCH_MIRROR_PID` and install `trap orch_log_exit EXIT`. Any early `fatal`/`exit 1` leaves `ORCH_MIRROR_PID` orphaned until Slurm cgroup teardown without running a final `orch_log_flush`, so the `FATAL:` message on `/tmp/*.err` is never flushed to `GCS_LIVE_LOG_URI`.
- **Trigger condition:** Any Stage-3 or Eval-QA launch failing an upfront argument/SHA guard within the first 60s before the background loop's first sleep finishes.

### P1-6. Missing `PYTHONDONTWRITEBYTECODE=1` in `orchard_nav_s2_launch.sh` and `orchard_vla_libero_s2_launch.sh`, plus unverified GCS bundle upload in `orchard_nav_s2_launch.sh`
- **Locations:** `work_nav_e2e_vla/orchard_nav_s2_launch.sh:113-119, 191, 261-266`, `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh:115-120, 151`.
- **Failure mechanism:**
  1. Unlike `orchard_{stage2,stage3,eval_qa}_launch.sh` and `orchard_train_nav_vla.sh:132`, neither `orchard_nav_s2_launch.sh` nor `orchard_vla_libero_s2_launch.sh` exports `PYTHONDONTWRITEBYTECODE=1` or passes `-B`. If submitted directly with `sbatch /project/.../orchard_*.sh` (as shown in `orchard_nav_s2_launch.sh:24`'s own usage header) rather than via `orchard_submit_gcs.sh`, `CODE_DIR`/`SCRIPT_DIR` resolves on `/project` and Python attempts to write `__pycache__/*.pyc` onto `/project`.
  2. `orchard_nav_s2_launch.sh:261-266` skips remote `gcloud storage ls` verification after upload (unlike `orchard_train_nav_vla.sh:379`) and silently exits `0` without uploading if `rc == 0` while `${OUT_DIR}/TRAIN_COMPLETE` is absent.
- **Trigger condition:** Direct `sbatch` of `orchard_nav_s2_launch.sh` or `orchard_vla_libero_s2_launch.sh` from `/project` when `/project` hits 0 free blocks/inodes.

### P1-7. `Qwen35NavPolicy.from_backbone(backbone_type="spatial_v2")` imports a nonexistent symbol and checks the wrong tokenizer path
- **Locations:** `work_nav_e2e_vla/nav_policy.py:519-535` (cf. `spatial_v2/train_stage2.py:592-613, 624`).
- **Failure mechanism:** `nav_policy.py:521` executes `from spatial_v2.train_stage2 import load_consolidated_spatial_v2`, which does not exist in `spatial_v2/train_stage2.py` (the consolidated loader is `cold_load_consolidated_bundle` at `train_stage2.py:624`, taking `dtype=` rather than `param_dtype=`). In addition, `nav_policy.py:531-535` checks `tok_dir / "tokenizer.json"` at the bundle root, whereas `export_consolidated_bundle` (`train_stage2.py:592`) writes tokenizer files into `tok_dir / "tokenizer/"`.
- **Trigger condition:** Calling `Qwen35NavPolicy.from_backbone` with `cfg.backbone_type == "spatial_v2"`. (`train_nav_vla.py:575, 736` bypasses this branch by routing `backbone_type == "spatial_v2"` to `SpatialV2NavPolicy.from_sealed_bundle`.)

### P1-8. `Qwen35NavPolicy.to()` and `.bfloat16()` do not preserve FP32 `rotary_emb.inv_freq` buffers
- **Locations:** `work_nav_e2e_vla/nav_policy.py:568-622` (cf. `spatial_v2/stage2_model.py:199-215` and `work_nav_e2e_vla/train_nav_vla.py:172-189`).
- **Failure mechanism:** `_snapshot_fp32_protected()` (`568-581`) snapshots and restores the 72 `linear_attn.{A_log, dt_bias, norm.weight}` `nn.Parameter`s across `super().to(...)` and `super().bfloat16()`, leaving registered floating-point buffers (`rotary_emb.inv_freq`, `rotary_pos_emb.inv_freq`) to be downcast to BF16 if a caller invokes `policy.bfloat16()` or `policy.to(dtype=torch.bfloat16)`. Downcasting RoPE inverse frequencies to BF16 quantizes long-horizon positional phases and fails `verify_gated_deltanet_fp32(..., check_rotary_buffers=True)`.
- **Trigger condition:** Calling `policy.bfloat16()` or `policy.to(dtype=torch.bfloat16)` on a `Qwen35NavPolicy` instance (e.g., during standalone inference/eval scripts; `train_nav_vla.py:786, 853, 882` calls `policy.to(device=device)` without `dtype=`).

---

## Verified Clean Checks

- **Stage-2 staggered 4-rank model & teacher initialization (`spatial_v2/train_stage2.py:210-237, 1301, 1544`):** Symmetric `dist.barrier()` per rank serializes CPU checkpoint deserialization and moves each rank's model to `cuda:<local_rank>` + `gc.collect()` + `malloc_trim(0)` before the next rank loads; verified non-overlapping in 2-rank Gloo tests (`test_spatial_v2_v1.py:2394-2398`) and bounded to 51.82 GiB cgroup peak on 4x H100 (`job 177192`).
- **`forkserver` DataLoader & `EpochRolloverIterator` (`spatial_v2/train_stage2.py:240-328, 1599-1600, 1803-1805`):** `multiprocessing_context="forkserver"` with `persistent_workers=False` spawns workers from a clean zygote (`ppid != trainer_pid`), joins prior epoch workers via `_shutdown_workers()` before `dataset.set_epoch()` / `sampler.set_epoch()` / `iter(loader)`, so epoch-seeded `MultiStreamStage2Dataset` schedules propagate into fresh workers with zero dual-epoch worker overlap.
- **Host/child/cgroup RSS telemetry & crash tracebacks (`spatial_v2/train_stage2.py:111-208, 330-340, 1189`):** Recursive grandchild traversal (`psutil` with `/proc/<pid>/task/<tid>/children` fallback) accurately captures `forkserver` worker RSS without broad `/proc` scans; cgroup v2 (`memory.current`) and v1 (`memory.usage_in_bytes`) readers never raise; `faulthandler` is armed for fatal signals and `SIGUSR1`.
- **Zero `/project` and `/home` writes on `stage2`, `stage3`, `eval_qa`, and `train_nav` (`N0`/`N1`):** Slurm `--output`/`--error` point to `/tmp`; `CLOUDSDK_CONFIG` copies `/project/community/jjyeung/gcloud/.` onto `/tmp` before any `gcloud` invocation so SQLite `credentials.db`/`access_tokens.db` never write to `/project`; `TMPDIR`, `HF_HOME`, `TORCH_HOME`, `TRITON_CACHE_DIR`, `XDG_CACHE_HOME`, `XDG_CONFIG_HOME`, and `MPLCONFIGDIR` all resolve under `/tmp`.
- **`sbatch --export=ALL` comma safety & partition/QoS flags (`spatial_v2/orchard_submit_gcs.sh:39-48, 97-104`):** Base64 `--wrap` avoids shell-quoting hazards; `--export=ALL` (unlike `--export=VAR=a,b`) preserves commas in exported `EXCLUDE_SCENES`, `BALANCED_BATCH_QUOTA`, and `BENCHMARKS`; `--gpus-per-node=4` (`stage2`/`stage3`/`eval_qa`/`vla_libero_s2`) and `--account=mt01 --gres=gpu:4` (`nav_s2`/`train_nav`) are never combined on the same `sbatch` invocation.
- **Nav `transformers==5.3.0` & `>=5.12` compatibility (`work_nav_e2e_vla/nav_policy.py:51-82, 146-169, 708-740`):** `_create_causal_mask_compat`, `_update_linear_attn_mask_compat`, and `_decoder_layer_takes_cache_pos` inspect signatures cleanly across `5.3.0` and `5.12+`; `build_tiny_qwen35_config` passes `.to_dict()` sub-configs required by `5.3.0`; FSDP2 `_register_qwen35_pytree` registers HF `ModelOutput` subclasses idempotently and preserves 72/72 `linear_attn.{A_log, dt_bias, norm.weight}` FP32 tensors through `export_qwen35_bundle_from_state_dict`.
