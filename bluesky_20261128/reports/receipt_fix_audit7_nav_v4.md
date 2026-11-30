# Receipt: Astra audit 7 fixes for Nav VLA v4 (lane `spatial_v2_v11/fix_audit7_nav_v4`, 2026-11-30)

**Verdict.** All 4 P0s and 5 P1s from `audit7_nav_v4_recipe.md` are fixed in `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`.

- **Tests.** All five nav test files pass on trinity-2-28 (CPU only, `CUDA_VISIBLE_DEVICES=""`, torch 2.11.0+cpu):
  - **86/86 in p1cpu** (transformers 5.12.1, 703 s).
  - **86/86 in tf530** (transformers 5.3.0, 704 s).
  - That is 79 existing tests plus 7 new ones. `bash -n` returns rc 0 on all three launchers.
- **Pre-fix proof.**
  - A behavior probe reports **BUG on all 9 findings** against the pre-fix snapshot and **FIXED on all 9** against the new tree.
  - The new test file fails 12/21 against the pre-fix code: all 7 new tests plus 5 tightened existing ones.
- **Upload.**
  - The new `nav_e2e_code_v4_fsdp2.tar.zst` is live on GCS, and its re-download byte-matches the work tree.
  - The previous v4 tar is backed up as `.prev_audit7`.
  - The v3 tar and `r2rce_g4_split_manifest.json` are unchanged.
- **Constraints.** I ran no Git, Slurm, or GPU job, deleted nothing, and did not touch Orchard job 177653.

## Fixes

| # | Finding | Fix (file) |
|---|---|---|
| P0-1 | Trace admission trusted the manifest `role`. Relabeled val_unseen episodes (`raw_split="val_unseen"`) could be traced. | `assert_trace_allowed` now requires **all** of the following: role `TRAIN_CAL_DEV_CALIBRATION_ONLY`; explicit `raw_split == "train"` (missing, `val_unseen`, or `val_seen` is refused); a split key that is not an eval or smoke key (`val_unseen*`, `val_seen*`, `rand100*`, `test*`); and non-empty manifest `scene_ids` that all lie in the 5 frozen `TRAIN_CAL_DEV_SCENES` (case-insensitive). `assert_trace_scenes_allowed` also checks every **loaded** episode's scene. Both checks run before any worker, simulator, or output directory. The merge repeats the manifest check, then checks every merged row's scene and every shard's `raw_split`. The merge does this whenever the shards were traced, even without `--trace-stop-curve`. (`eval_nav_closed_loop.py`) |
| P0-2 | The flat N0/N1 head ignored a finite τ: it used 4-way argmax, while the curve used `p ≥ τ`. | New `uses_stop_threshold_rule(cfg)`. A flat head keeps the exact v3 `argmax(logits)` unless the threshold rule applies, which happens when: the threshold was set explicitly (new config field `stop_threshold_explicit`, default False, set by `--stop-threshold` or `update_bundle_stop_threshold`); the mode is `rem_dist` or `prob_or_rem_dist`; or STOP is suppressed for a trace. In those cases the head uses `decide_stop(softmax[0] ≥ τ …)` with fallback `1 + argmax(logits[1:])`. `worker_ready` records `uses_threshold_rule`. With probabilities [.40, .30, .20, .10]: legacy → STOP; explicit τ = 0.5 → FORWARD, matching the curve. Live and offline decisions agree for τ ∈ {.05, .35, .4, .41, .5, .9}. (`nav_policy.py`, `nav_policy_worker.py`, `spatial_v2_nav_bridge.py`) |
| P0-3 | The merge compared only requested overrides. | `worker_ready` now also carries `suppress_stop` and `uses_threshold_rule`; it already carried the effective `stop_threshold`, `stop_rem_dist_m`, and `stop_decision_mode`. All five keys are in `MERGE_EQUAL_READY_KEYS`. A disagreement fails `--merge-only` closed, even when every override flag is null. (`eval_nav_closed_loop.py`, `nav_policy_worker.py`) |
| P0-4 | Multi-rank `--sharding none` gave independent optimizers and raced writes to the best bundle. | `WORLD_SIZE > 1` with `--sharding none` and no DeepSpeed now raises `ValueError("Multi-rank training requires --sharding fsdp2 (or deepspeed); --sharding none is single-rank only")`. This happens before the process group, the output directory, or the optimizers are created. (`train_nav_vla.py`) |
| P1-1 | The S2 STOP BCE had zero gradient at a raw logit of +20 because of the `max=-1e-7` clamp. | New `factorized_smoothed_stop_bce`, which needs no clamp: log p = `nav_logits[:,0]` and log(1−p) = `logsumexp(nav_logits[:,1:])` = logsigmoid(−s). The gradient is exactly σ(s) − t at every s. Move log-probs are `nav[:,1:] − logsumexp(…)`. **This also removes a second defect the new test exposed:** the old decomposed move NLL leaked a spurious −σ(s) gradient into the STOP logit. At +20, total d(loss)/d(bias) was 1.00 before and is 0.05 now, which equals σ(20) − 0.95. The raw `stop_head` logit is still exported, detached, as `stop_logit_raw` (see Deviations). (`spatial_v2_nav_bridge.py`) |
| P1-2 | `best_bundle/` replacement was atomic per file, not per checkpoint. | `export_best_bundle` runs these steps in order: (1) atomically set `BEST_BUNDLE_READY.json` to `{"status":"WRITING"}`; (2) write weights, `nav_policy_config.json` / `nav_bridge_config.json` / `model_config.json`, and `dtype_manifest.json`, each via `*.tmp` → `os.replace`; (3) write `best_val.json`; (4) write `BEST_BUNDLE_READY.json` **last**. The final marker holds `step`, `weights_file`, the exact `weights_sha256`, `val_composite_score`, and the sha256 of every top-level file. Both training launchers run `verify_best_bundle_ready` before uploading `best_bundle/`. If the marker is missing or still WRITING, or any hash mismatches, the launcher skips that upload, still uploads `final_bundle/` and the logs, and exits 7. Hashing happens in place, with no copies and no deletions. (`train_nav_vla.py`, `nav_policy.py`, `spatial_v2_nav_bridge.py`, `orchard_train_nav_vla.sh`, `orchard_nav_s2_launch.sh`) |
| P1-3 | The curve had no combined rule and no threshold-specific OSR. | Each τ on `stop_prob` and on `pred_rem_dist_m` now reports SR, SPL, NE, prefix **OSR**, **mean_steps**, stop_rate, and mean_stop_step. A new `prob_or_rem_dist` curve covers a 4 × 4 grid (τ_prob ∈ {.1, .25, .5, .75} × τ_rem ∈ {.5, 1, 1.5, 2} m) and adds `best_prob_or_rem_dist_by_SR/SPL`. On the fake-Habitat harness, τ = 0.5 reproduces the real thresholded run's SR, SPL, NE, OSR (exactly) and mean_steps. (`eval_nav_closed_loop.py`) |
| P1-4 | Non-finite validation could win checkpoint selection. | Validation now checks finiteness on STOP probabilities, per-row move/action logits, rem-dist predictions, and every metric. Any non-finite value gives `val_all_finite=False` and `val_composite_score=-inf`. New `select_is_best` never selects such a validation, even as the first one. (`train_nav_vla.py`) |
| P1-5 | The S2 hook was a bound method, which created a policy ↔ hook reference cycle. | Hooks are now closures over a plain `self._hook_stash` dict. The rem-dist hook additionally holds only a `weakref` to the head. With `gc.disable()`, `del policy` frees the policy immediately; the pre-fix pattern keeps it alive until `gc.collect()`. (`spatial_v2_nav_bridge.py`) |

## Evidence

**Behavior probe** (`audit7_behavior_probe.py`; logs in `stage/nav_code_v4_audit7/evidence/{prefix,iter3}/probe.log`):

| finding | pre-fix tree | fixed tree |
|---|---|---|
| P0-1 | `raw_split=val_unseen` relabeled as train_cal_dev is **admitted** | refused |
| P0-2 | flat head, τ = .5, p = .40 → **STOP**; the curve says no STOP | FORWARD (matches the curve) |
| P0-3 | loaded τ .5 vs .3 → **0 mismatches** | `workers disagree on worker_ready.stop_threshold` |
| P0-4 | no explicit refusal (dies later at rendezvous; under torchrun it would train) | explicit `ValueError`, no output directory |
| P1-1 | d stop_loss/d bias = **0.0000**; d total/d bias = **1.0000** | 0.0500 / 0.0500 (exact) |
| P1-3 | no per-τ OSR or steps, no combined curve | present |
| P1-4 | NaN STOP probability → score **0.9875**, selected as first best | −inf, never selected |
| P1-5 | policy **alive** after `del` with GC disabled | freed |
| P1-2 | no READY marker, no launcher check | present in the trainer and in both launchers |

**Tests.** The 7 new tests in `test_nav_v4_stop_fix.py` §11:

- `test_trace_admission_rejects_relabeled_val_unseen_and_non_train_raw_split`:
  - Manifest gate: 11 refusal cases.
  - CLI refusals for the worker, the single run, and `--merge-only`, with zero `WORKER_START` events and no output directory.
  - A forged manifest whose episodes live in val_unseen scenes is refused on the loaded episodes.
  - The merge refuses rows tampered to `sceneA` and shard metadata tampered to `raw_split`.
- `test_flat_head_stop_threshold_parity_with_offline_curve`
- `test_merge_fails_closed_on_different_effective_loaded_stop_rules`: covers all 5 keys.
- `test_multi_rank_unsharded_training_is_rejected`
- `test_s2_raw_stop_logit_gradient_at_plus20_and_hook_lifetime`:
  - Unit check in FP32 and BF16.
  - Tiny S2 policy in FP32 and under CPU BF16 autocast.
  - The weakref check, plus a demonstration that it catches the bound-method pattern.
- `test_best_bundle_ready_marker_detects_interrupted_or_mismatched_export`:
  - Python check and the launchers' own shell function, extracted verbatim.
  - Cases: new weights under an old marker, a WRITING marker, a stale `best_val.json`, and no marker.
- `test_non_finite_validation_never_selected_as_best`: flat and factorized heads.

**Tightened existing tests:**

- The legitimate trace tests now use `raw_split="train"` and episodes rehomed into 3 frozen calibration scenes.
- The curve test checks OSR, mean_steps, and the 16-point combined grid against an independent implementation, including the case where distance crosses at step 2 and probability at step 8.
- Both 2-rank FSDP2 CLI runs (N0 and Spatial-V2) verify `BEST_BUNDLE_READY.json` through Python and through both launchers.

**Locations:**

- Test runs: `/scratch/jjyeung/nav_v4_audit7_tests_20261130/iter3/` on trinity-2-28. `md5.txt` equals the trinity-2-18 work tree (`6e50e75d…`).
- Pre-fix control: `…/prefix/prefix_control_final.log`. Copies of both are in `stage/nav_code_v4_audit7/evidence/`.

## Code tar

- `stage/nav_code_v4_audit7/nav_e2e_code_v4_fsdp2.tar.zst`:
  - **168,800 B**, sha256 `654f3832618b6fc77ac54a4c5c44d31b1df1df475767199d1eb13d6091163e15`.
  - The same 31-member list as v4, owner 0/0, no `__pycache__` or `.pyc`.
  - Per-file diffs against the pre-fix snapshot are in `stage/nav_code_v4_audit7/diffs/`.
- GCS, all through `gcloud_orchard.sh`, single-stream (`upload_verify.log`):
  - Backup: `nav_e2e_code_v4_fsdp2.tar.zst.prev_audit7` (158,538 B; sha256 `b15a1108…a7f8`, verified equal to the old v4) and `.sha256.prev_audit7`, both copied with `--no-clobber`.
  - Upload: new `nav_e2e_code_v4_fsdp2.tar.zst` (168,800 B) and `.sha256`, at 2026-11-30T13:37:57Z.
- Re-download to `/tmp/verify_nav_v4_audit7_code/`:
  - `sha256sum -c` OK; `zstd -dc | tar -tf -` rc 0 0.
  - Member list equals the pack list.
  - **27/27 files byte-match** the work tree.
- Untouched:
  - `nav_e2e_code_v3_fsdp2.tar.zst` is 134,262 B, 2026-11-30T05:59:32Z, both before and after.
  - `r2rce_g4_split_manifest.json` has sha256 `f164d97d…0b9dd9` both in the work tree and in the packed copy.

## Deviations and risks

- **P1-1 does not put a hook-captured raw logit into the loss.** My first version did, and it crashed the 2-rank FSDP2 Spatial-V2 CLI test with `setStorage … storage of size 0` on `move_head.weight`. A gradient path through a tensor captured inside an FSDP2 unit skips that unit's pre-backward unshard hook. The `logsumexp` formulation is the same smoothed BCE and has the same exact gradient σ(s) − t, but it flows through the head's output, so it is FSDP2-safe. The raw logit is still captured, detached, as `stop_logit_raw` for diagnostics.
- **Behavior change for flat heads.** `update_bundle_stop_threshold` (used by `calibrate_and_overfit_v3.py`) now marks a flat N0/N1 bundle `stop_threshold_explicit=True`, and so does an eval with `STOP_THRESHOLD` / `--stop-threshold`. Those runs now use `p_stop ≥ τ`, not argmax. Flat `prob_or_rem_dist` now uses `p ≥ τ OR rem ≤ τ_rem`, not `argmax OR rem`. Default v3 evals are unchanged.
- **Inference STOP for Spatial-V2 is unchanged.** It still uses `sigmoid(decomposed stop_logit)`. At logits above about 16 the decomposed logit saturates, but the decision does not change because p ≈ 1.
- **OSR uses strict `<` 3 m**, the real `navrun.metrics` rule (`osr = float(min(distances) < radius)`), not the brief's `≤`. This keeps parity with `vln_metrics`.
- **The S2 launcher now exits 7** (not 0) when `best_bundle/` fails its check; `final_bundle/` and the logs are still uploaded. Hashing a ~40 GB S2 best bundle adds about 1 minute per new best on rank 0, plus one pass in the launcher.
- **rm_guard false positive.** It blocked one launcher-patch command because the command contained a grep pattern for deletion commands. It queued that command in `PENDING_USER_COMMANDS.md` (queued 2026-11-30T13:01:25Z). I appended a note: the row deletes nothing and only needs ticking off.
- **GPU behavior is untested**, as in audit 7: there are no H100, VRAM, or step-2500 results. All verification is CPU and gloo with tiny models.
