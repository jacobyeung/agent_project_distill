# Lane: `spatial_v2_v11/build_nav_v4_recipe` — Build Backward-Compatible Nav VLA v4 Recipe (Fix STOP Collapse & Turn Prior)

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/diag_n0_stop_collapse.md` first.
Our official 600-ep closed-loop `N0` evaluation (`JOB 177638`) reached **`OSR = 36.33%`** with only **`5.07%` collisions**, yet scored **`SR = 0.33%`** (`7/119,611` STOPs, `median max_stop_prob = 0.00067`, AUROC `0.563`) due to three verified training-recipe root causes (zero code bugs):
1. **Single-frame STOP memorization:** Only `998` terminal STOP frames replayed `20×`, while `t-1` (`0.25 m` away) is labeled non-STOP.
2. **`polar_cond` sentinel shortcut (`nav_policy.py:398-404`):** `aux_polar` targets `r=0` ONLY on the exact STOP frame and feeds `h_dec` into `stop_head` (Spearman `-0.46`, `p=3e-33`).
3. **`3:2:2` turn-heavy quota:** Oversamples turns `2×` vs natural R2R-CE (`64%` eval turns vs `34%` expert -> `16.8 m` wandering).

Your job is to implement the clean, 100% **backward-compatible** **Nav VLA v4** training + calibration + evaluation recipe in `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/` (for `N0`, `N1`, and `Spatial-V2 v1.1` Stage-4b alike!), verify ALL existing 65 tests + new v4 tests in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0) on `trinity-2-28` (CPU only), and pack/upload/verify a **NEW versioned code tar** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst` (NEVER overwrite `nav_e2e_code_v3_fsdp2.tar.zst`!).

## Exact Engineering Spec (Keep 100% Backward Compatibility With Existing v3 Bundles!)

1. **Freeze `manifests/r2rce_g4_split_manifest.json` (DO NOT TOUCH IT!) & Add Companion `manifests/r2rce_train_cal_dev_manifest.json`:**
   - Generate `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/manifests/r2rce_train_cal_dev_manifest.json` deterministically from the exact `84` episodes of `train_10pct_s0` whose scene is in the 5 excluded scenes (`1LXtFkjw3qL`, `5q7pvUzZiYa`, `7y3sRwLe3Va`, `VFuaQ6m2Qom`, `VLzqgDo317F`), preserving `train_10pct_s0` ordering, with `"raw_split": "train"`, `"role": "TRAIN_CAL_DEV_CALIBRATION_ONLY"`, `"scene_ids"`, `"ordered_id_sha256"`. Assert 0 overlap with `val_unseen_600_s0` scenes and 0 overlap with the 56 training scenes!

2. **Dense Remaining-Path-Distance Target + Soft STOP Positives (`nav_dataset.py`):**
   - Compute exact cumulative remaining GT path length `rem_dist_m[t]` for every step `t` from the `positions` array already saved inside each episode `.npz` shard (zero re-rendering!): `rem_dist_m[-1] = 0.0`, `rem_dist_m[t] = rem_dist_m[t+1] + ||positions[t+1] - positions[t]||_2`. (For wall-recovery shards where `positions` may not end at the goal or `_is_recovery=True`, set `rem_dist_valid = 0.0` and `is_soft_stop = False`!)
   - Add optional `stop_radius_m: float = 0.0` to `R2RCETrajectoryDataset` (default `0.0` preserves v3 behavior; v4 sets `stop_radius_m = 1.0`):
     - Return `rem_dist_gt = log1p(rem_dist_m[t])` (`float32`), `rem_dist_m` (`float32`), `rem_dist_valid` (`float32`, `1.0` for clean GT episodes, `0.0` for recovery shards), and `stop_target` (`1.0` if `action_gt == 0` OR (`not is_recovery` and `stop_radius_m > 0` and `rem_dist_m[t] <= stop_radius_m`) else `0.0`).
     - Expose `sample_stop_flags: List[bool]` (matching `stop_target == 1.0`) so the balanced batch sampler in `train_nav_vla.py` draws STOP-bucket samples from ALL `~5,000` soft-STOP frames instead of only `998` terminal frames!
     - Keep `action_gt` unchanged (exact expert discrete action `0/1/2/3`), so `move_head` STILL receives exact expert move labels (`1/2/3`) on non-terminal frames within `<= 1.0 m`!
   - Update `SyntheticCausalNavDataset` and `nav_collate_fn` cleanly to include `rem_dist_gt`, `rem_dist_m`, `rem_dist_valid`, `stop_target`.

3. **Decoupled `stop_head` + `rem_dist_head` + Label Smoothing (`nav_policy.py` & `spatial_v2_nav_bridge.py`):**
   - Add backward-compatible fields to `NavPolicyConfig` (with v3 defaults so existing `N0`/`N1` bundles cold-load identically!):
     - `stop_uses_polar_cond: bool = True` (v4 sets `False`: `stop_head` reads `h`, NOT `h_dec`, breaking the `r=0` sentinel shortcut; `move_head` keeps `h_dec`!).
     - `use_rem_dist_head: bool = False` (v4 sets `True`: small MLP `rem_dist_head(h)` predicting `log1p(rem_dist_m)` via SmoothL1 loss weighted by `rem_dist_weight: float = 0.5`, masked by `rem_dist_valid`).
     - `stop_label_smoothing: float = 0.0` (v4 sets `0.05`: smooths binary STOP targets to `[eps, 1 - eps]` in `binary_cross_entropy_with_logits`, preventing `-10` logit saturation).
     - `stop_radius_m: float = 0.0` (recorded in `nav_policy_config.json` provenance!).
     - `stop_decision_mode: str = "prob"` (`"prob"` default; optional `"rem_dist"` or `"prob_or_rem_dist"` with `stop_rem_dist_m: float = 1.0`).
   - Return `pred_rem_dist_log` / `pred_rem_dist_m = expm1(max(pred, 0))` in `forward` and `act_step_cached` (when `use_rem_dist_head=True`, else `None`).
   - Ensure `spatial_v2_nav_bridge.py` (`SpatialV2NavPolicy`) forwards and exports ALL these fields identically (and preserves `72/72` FP32 GDN + `da3_metric_exported=False`).
   - Verify cold-reload parity test (`0.0` max abs diff) covers `stop_logit`, `move_logits`, `aux_polar`, AND `pred_rem_dist_log`!

4. **In-Loop Held-Out `train_cal_dev` Validation, Natural-Prior Quota (`1,9,3,3`), & Best-Checkpoint Export (`train_nav_vla.py`, `orchard_train_nav_vla.sh`, `orchard_nav_s2_launch.sh`):**
   - Add CLI args to `train_nav_vla.py` (all optional with backward-compatible v3 defaults!):
     - `--stop-radius-m` (float, default `0.0`), `--stop-uses-polar-cond` / `--no-stop-uses-polar-cond` (default `True`), `--use-rem-dist-head` (default `False`), `--rem-dist-weight` (float, default `0.5`), `--stop-label-smoothing` (float, default `0.0`).
     - `--val-every` (int, default `0` = off; v4 sets `250`): when `> 0` and `--exclude-scenes` is non-empty, build an open-loop validation dataset strictly from those excluded scenes (`allowed_scenes=exclude_scenes`, `extra_shard_dirs=None`) and evaluate every `val_every` steps across ALL FSDP2 ranks (distributed shard + `all_gather`/all-reduce — ZERO FSDP2 deadlocks, clean `model.eval()` -> `model.train()`!).
     - Compute exact held-out `train_cal_dev` metrics on every validation pass:
       - `val_terminal_stop_auroc` (exact terminal `action_gt == 0` vs non-terminal),
       - `val_near1m_stop_auroc` (`rem_dist_m <= 1.0` vs `> 1.0`),
       - `val_rem_dist_mae_m` (if `use_rem_dist_head`),
       - `val_move3_acc` (3-way move accuracy on non-STOP frames),
       - `val_composite_score = 0.5 * val_near1m_stop_auroc + 0.3 * val_move3_acc + 0.2 * max(0.0, 1.0 - val_rem_dist_mae_m / 5.0)` (if no `rem_dist_head`, `0.6 * val_near1m_stop_auroc + 0.4 * val_move3_acc`).
     - Whenever `val_composite_score` beats the best so far, export/update `out_dir / "best_bundle"` (rank 0 after FSDP2 `full_state_dict` gather, overwriting cleanly via atomic replace or temp staging inside `/tmp` — NEVER use `rm` / `shutil.rmtree`! Instead write `best_bundle/policy_weights.safetensors.tmp` and `os.replace` onto `best_bundle/policy_weights.safetensors` so ZERO deletions happen!). Record `best_val_step`, `best_val_metrics`, and `val_history` in `metrics.jsonl` and `run_summary.json`!
   - Update `orchard_train_nav_vla.sh` and `orchard_nav_s2_launch.sh` to support env vars (with v3 defaults unless `NAV_RECIPE=v4` or explicit env vars are passed!):
     - When `NAV_RECIPE=v4`: default `STOP_RADIUS_M=1.0`, `STOP_USES_POLAR_COND=0`, `USE_REM_DIST_HEAD=1`, `REM_DIST_WEIGHT=0.5`, `STOP_LABEL_SMOOTHING=0.05`, `BALANCED_BATCH_QUOTA=1,9,3,3`, `VAL_EVERY=250`, and upload BOTH `best_bundle/` (if created) AND `final_bundle/` to GCS!
     - Keep `NAV_RECIPE=v3` as default when unset so existing v3 tests/scripts stay 100% intact.

5. **`train_cal_dev` Closed-Loop Eval + One-Pass Offline `tau` Sweep (`eval_nav_closed_loop.py`, `nav_policy_worker.py`, `orchard_eval_nav_launch.sh`):**
   - In `eval_nav_closed_loop.py`:
     - Read `raw_split = manifest["splits"][split_key].get("raw_split", "val_unseen")` when loading Habitat episodes so `--split-key train_cal_dev --split-manifest .../r2rce_train_cal_dev_manifest.json` works cleanly!
     - Add optional CLI overrides: `--stop-threshold` (float, optional override of bundle `stop_threshold`), `--stop-rem-dist-m` (float, optional), `--stop-decision-mode` (`prob|rem_dist|prob_or_rem_dist`, optional), forwarded to `nav_policy_worker.py` and recorded in `eval_meta.json`, `summary.json`, and `MERGE_EQUAL_META_KEYS`!
     - Add optional `--trace-stop-curve` flag (ONLY allowed when `split_role == "TRAIN_CAL_DEV_CALIBRATION_ONLY"` — REFUSE with `ValueError` on `G4_DECISIVE_CLOSED_LOOP_EVAL` / `val_unseen_600_s0` so `val_unseen` can NEVER be tuned!!): suppresses STOP (`tau=inf`) during rollout while saving per-step `(step, stop_prob, pred_rem_dist_m, dist_to_goal_m, path_len_m)` in each episode row, and computes exact offline `SR(tau)` / `SPL(tau)` across a log+linear grid `[1e-4..0.95]` for `stop_prob` AND `[0.25..3.0 m]` for `pred_rem_dist_m` in `--merge-only` (`stop_calibration_curve` in `summary.json`)!
   - Update `orchard_eval_nav_launch.sh` to support `GCS_EVAL_ASSETS_TAR` override (default `r2rce_val_unseen_eval_assets.tar.zst`; `train_cal_dev` passes `r2rce_train_cal_dev_eval_assets.tar.zst` + `SPLIT=train_cal_dev` + `SPLIT_MANIFEST=${CODE_DIR}/manifests/r2rce_train_cal_dev_manifest.json`), plus optional `STOP_THRESHOLD`, `STOP_REM_DIST_M`, `STOP_DECISION_MODE`, `TRACE_STOP_CURVE=1`.

## Testing, Dual-Env Verification & New Versioned Tar (`nav_e2e_code_v4_fsdp2.tar.zst`)
1. Write comprehensive unit tests in `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/test_nav_v4_stop_fix.py` covering:
   - `rem_dist_m` exact computation + recovery shard masking + soft STOP `<= 1.0 m` bucket expansion + move label preservation.
   - Backward compatibility: v3 bundle config (without new keys) still loads & matches v3 behavior (`stop_uses_polar_cond=True`, `use_rem_dist_head=False`, `stop_label_smoothing=0.0`).
   - v4 forward/backward/cold-reload parity (`0.0` max abs diff on `stop_logit`, `move_logits`, `aux_polar`, `pred_rem_dist_log`), decoupled `stop_head` zero gradient from `polar_cond_mlp`, label smoothing non-saturation, `SpatialV2NavPolicy` v4 compatibility (`72/72` FP32 GDN, `da3_metric_exported=False`).
   - In-loop `train_cal_dev` open-loop validation metrics (`terminal_stop_auroc`, `near1m_stop_auroc`, `rem_dist_mae_m`, `move3_acc`) + atomic `best_bundle` update without deletions.
   - `r2rce_train_cal_dev_manifest.json` exact 84 episodes, 5 scenes, 0 overlap with `val_unseen_600_s0` and 56 train scenes; `r2rce_g4_split_manifest.json` sha256 unchanged (`f164d97d...`).
   - `--trace-stop-curve` exact offline `SR(tau)` / `SPL(tau)` verification on `train_cal_dev` AND fail-closed refusal on `val_unseen_600_s0`!
   - `orchard_train_nav_vla.sh` / `orchard_nav_s2_launch.sh` / `orchard_eval_nav_launch.sh` `bash -n` rc 0 + `NAV_RECIPE=v4` arg wiring.
2. Run ALL FIVE test files (`test_nav_e2e.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`, `test_nav_eval_orchard.py`, `test_nav_v4_stop_fix.py`) on `trinity-2-28` (CPU ONLY, `CUDA_VISIBLE_DEVICES=""`) in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0), staged under `/scratch/jjyeung/nav_v4_tests_20261130/`.
3. Pack `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/` cleanly (`--numeric-owner --owner=0 --group=0`, NO `__pycache__` / `.pyc` / backups!) into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_v4/nav_e2e_code_v4_fsdp2.tar.zst` + `.sha256` (NEVER pipe `2>&1` into `zstd`/`tar`!).
4. Upload single-stream to **NEW GCS path** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst` + `.sha256` via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, re-download to `/tmp/verify_nav_v4_code/`, verify `sha256sum -c`, `zstd -dc | tar -tf -`, and byte-match every file against `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`.
5. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_build_nav_v4_recipe.md` and return a concise `<= 15`-line summary.

## Hard Constraints
- **DO NOT touch or overwrite `nav_e2e_code_v3_fsdp2.tar.zst` on GCS or `manifests/r2rce_g4_split_manifest.json`!**
- **ZERO deletions (`rm`, `rmdir`, `unlink`, `shutil.rmtree`, `Path.unlink`, `os.remove`, `git clean`)** anywhere in scripts, code, or commands!
- **ZERO Git commands, ZERO Slurm submissions, ZERO GPU usage (`CUDA_VISIBLE_DEVICES=""` always).**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`** for GCS commands.
