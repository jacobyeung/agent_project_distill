# Lane: `spatial_v2_v11/fix_audit7_nav_v4` — Remediate ALL Astra-6.2 Audit #7 P0/P1 Findings in Nav VLA v4 (`work_nav_e2e_vla`)

## Context
Independent third-family Cross-Check Audit #7 (`openai/openai/gpt-6.2-astra`, `--read-only`, `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit7_nav_v4_recipe.md`) audited Checkpoint `#57` (`80de8e2`) and verified that data causality, soft-STOP recovery masking, `1,9,3,3` move-label preservation, train/val scene disjointness, v3 backward compatibility, and FSDP2 validation collective sync all hold — and caught **4 verified P0s and 5 verified P1s** across eval tracing, merge provenance, unsharded multi-rank safety, S2 STOP logit saturation, validation finiteness, and hook lifetime.

Your job is to fix ALL 9 findings cleanly in `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`, add/update tests in `test_nav_v4_stop_fix.py` proving every fix catches the pre-fix bug, run ALL FIVE nav test files in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0) on `trinity-2-28` (CPU only), back up `.prev_audit7` + upload + re-download-verify the updated `nav_e2e_code_v4_fsdp2.tar.zst` on GCS (NEVER touch `nav_e2e_code_v3_fsdp2.tar.zst`!), and write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_audit7_nav_v4.md`.

## Exact Fixes Required (All 4 P0s + All 5 P1s)

### P0 Fixes
1. **P0-1 — Bind `--trace-stop-curve` admission to `raw_split == "train"` AND trusted `train_cal_dev` scenes/manifest (`eval_nav_closed_loop.py`):**
   - Require ALL of:
     - `split_role == "TRAIN_CAL_DEV_CALIBRATION_ONLY"`,
     - `raw_split == "train"` (reject `"val_unseen"`, `"val_seen"`, `"test"`, or missing),
     - split key is NOT an eval/smoke split (`val_unseen*`, `rand100`, `test*`),
     - every scene in the manifest's `scene_ids` AND every loaded episode's `scene` is strictly in the 5 frozen `train_cal_dev` scenes (`{"1LXtFkjw3qL", "5q7pvUzZiYa", "7y3sRwLe3Va", "VFuaQ6m2Qom", "VLzqgDo317F"}`, case-insensitive) — zero `val_unseen` scenes or relabeled `val_unseen` episodes can ever pass!
   - Enforce this in BOTH `evaluate_closed_loop` (before worker/sim launch AND again on loaded episodes) AND `merge_worker_outputs`.
   - Update the fake-Habitat trace test in `test_nav_v4_stop_fix.py` so legitimate trace tests use `raw_split="train"` + allowed calibration scene IDs, and add a new negative test proving relabeled `val_unseen` episodes or `raw_split="val_unseen"` are REJECTED!

2. **P0-2 — Flat non-factorized N0/N1 head STOP-threshold parity (`nav_policy.py` & `eval_nav_closed_loop.py`):**
   - In `nav_policy.py:act_step_cached` (`factorized_stop_head == False`):
     - When `stop_decision_mode == "prob"` and no explicit custom threshold is active (default `stop_threshold is None` or legacy v3 config without explicit threshold override): preserve exact legacy v3 4-way `argmax(logits)`!
     - When an explicit `stop_threshold` override is active (or `stop_decision_mode in ("rem_dist", "prob_or_rem_dist")`, or when calibrating a threshold on a non-factorized bundle): evaluate `stop_prob >= float(stop_threshold)` (with move fallback `1 + argmax(logits[1:])`), matching the offline calibration curve 100%!
     - Record `uses_threshold_rule` cleanly in `worker_ready` and verify parity in a unit test with probabilities `[0.40, 0.30, 0.20, 0.10]` at `tau=0.5`!

3. **P0-3 — Four-rank merge MUST validate effective loaded STOP rules (`eval_nav_closed_loop.py` & `nav_policy_worker.py`):**
   - Ensure `nav_policy_worker.py` emits effective loaded `stop_threshold`, `stop_rem_dist_m`, `stop_decision_mode`, and `suppress_stop` inside `ready_info` (`worker_ready`).
   - Add `"stop_threshold"`, `"stop_rem_dist_m"`, `"stop_decision_mode"`, and `"suppress_stop"` to `MERGE_EQUAL_READY_KEYS` in `eval_nav_closed_loop.py` so `--merge-only` fails closed if any two shards loaded different effective STOP rules (even when CLI override flags were `None`)!

4. **P0-4 — Reject multi-rank unsharded training (`train_nav_vla.py`):**
   - At startup in `train_nav_vla.py`, if `world_size > 1` and `sharding == "none"`, raise `ValueError("Multi-rank training requires --sharding fsdp2 (or deepspeed); --sharding none is single-rank only")` before initializing training/optimizers!

### P1 Fixes
5. **P1-1 — S2 raw STOP logit before `logsigmoid` clamp (`spatial_v2_nav_bridge.py`):**
   - Capture the raw `stop_logit` directly from `nav_action_head.stop_head` (without keeping a `self` reference cycle — see P1-5!) instead of reconstructing `log_p_stop - log_p_not_stop` after the `max=-1e-7` clamp, so `smoothed_stop_bce` retains exact non-zero gradient even at large positive logits (e.g. `+20.0`)! Add a unit test at raw logit `+20.0` proving non-zero gradient in FP32 and BF16.

6. **P1-2 — Detectable crash-safe `best_bundle/` provenance (`train_nav_vla.py`, `orchard_train_nav_vla.sh`, `orchard_nav_s2_launch.sh`):**
   - In `export_best_bundle`: write weights + config + manifest + `best_val.json` via `*.tmp` -> `os.replace`, then compute the exact sha256 of the weights file (`policy_weights.safetensors` or `model_consolidated.safetensors`) and atomically write `BEST_BUNDLE_READY.json` (`{"step": step, "weights_file": ..., "weights_sha256": ..., "val_composite_score": ...}`) LAST via `.tmp` -> `os.replace`!
   - In `orchard_train_nav_vla.sh` and `orchard_nav_s2_launch.sh`: before uploading `best_bundle/`, verify `BEST_BUNDLE_READY.json` exists and its `weights_sha256` matches the actual weights file (fail closed on mismatch — zero extra 40 GB disk slots, zero deletions!).

7. **P1-3 — Threshold-specific `OSR(tau)` AND combined `prob_or_rem_dist` curve (`eval_nav_closed_loop.py`):**
   - In `compute_stop_calibration_curve`, compute prefix-exact `OSR(tau)` (`min(dist_to_goal_m[:t_stop+1]) <= 3.0`), `SR(tau)`, `SPL(tau)`, `NE(tau)`, and `mean_steps(tau)` for every threshold `tau` on both marginal curves (`prob_curve` and `rem_dist_curve`), PLUS a compact combined `prob_or_rem_dist_curve` over a representative `(tau_prob, tau_rem_dist)` grid (e.g., `tau_prob in [0.1, 0.25, 0.5, 0.75]` × `tau_rem_dist in [0.5, 1.0, 1.5, 2.0]`) so combined-rule selection also has exact prefix `vln_metrics` parity!

8. **P1-4 — Reject non-finite validation predictions (`train_nav_vla.py`):**
   - In `run_open_loop_validation` / composite scoring: explicitly check finiteness (`np.all(np.isfinite(...))`) on STOP probs, move logits, and `rem_dist` predictions; record `val_all_finite` (`bool`), return `val_composite_score = float("-inf")` / `is_best = False` whenever any validation prediction or metric is non-finite so a NaN checkpoint (even at step 250!) can NEVER be selected as `best_bundle`!

9. **P1-5 — Eliminate `self` reference cycle in S2 forward hooks (`spatial_v2_nav_bridge.py`):**
   - Store hook capture outputs in a lightweight plain dict/list (e.g., `self._hook_stash: Dict[str, Optional[torch.Tensor]] = {}` captured by closure over `stash` ONLY, NOT over `self`!) so `del ref_pol; gc.collect()` or plain `del ref_pol` without cyclic GC releases the policy cleanly! Add a unit test using `weakref.ref(policy)` + `gc.disable()` + `del policy` proving immediate refcount=0 deallocation!

## Testing, Dual-Env Verification & GCS Upload (`nav_e2e_code_v4_fsdp2.tar.zst`)
1. Run `bash -n` on `orchard_train_nav_vla.sh`, `orchard_nav_s2_launch.sh`, `orchard_eval_nav_launch.sh`.
2. Run ALL FIVE test files (`test_nav_e2e.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`, `test_nav_eval_orchard.py`, `test_nav_v4_stop_fix.py`) on `trinity-2-28` (CPU ONLY, `CUDA_VISIBLE_DEVICES=""`) in BOTH `p1cpu` (5.12.1) and `tf530` (5.3.0), staged under `/scratch/jjyeung/nav_v4_audit7_tests_20261130/`.
3. Pack deterministically (`--numeric-owner --owner=0 --group=0`, NO `__pycache__` / `.pyc` / backups) into `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_code_v4_audit7/nav_e2e_code_v4_fsdp2.tar.zst` + `.sha256` (NEVER pipe `2>&1` into `zstd`/`tar`!).
4. Back up existing `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst` (+ `.sha256`) to `.prev_audit7` (`--no-clobber`), upload the new `nav_e2e_code_v4_fsdp2.tar.zst` + `.sha256` single-stream (`CLOUDSDK_STORAGE_PARALLEL_COMPOSITE_UPLOAD_ENABLED=False`), re-download to `/tmp/verify_nav_v4_audit7_code/`, verify `sha256sum -c`, `zstd -dc | tar -tf -`, and byte-match every file against `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`! (Confirm `nav_e2e_code_v3_fsdp2.tar.zst` and `r2rce_g4_split_manifest.json` remain untouched!)
5. Write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_fix_audit7_nav_v4.md` and return a concise `<= 15`-line summary.

## Hard Constraints
- **DO NOT touch `nav_e2e_code_v3_fsdp2.tar.zst`, `manifests/r2rce_g4_split_manifest.json`, or running Orchard job `177653`!**
- **ZERO deletions (`rm`, `rmdir`, `unlink`, `shutil.rmtree`, `Path.unlink`, `os.remove`, `git clean`)** anywhere! (Also avoid naming any Python variable `rm` so `rm_guard` never false-triggers!)
- **ZERO Git commands, ZERO Slurm submissions, ZERO GPU usage (`CUDA_VISIBLE_DEVICES=""` always).**
- **ONLY `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`** for GCS commands.
