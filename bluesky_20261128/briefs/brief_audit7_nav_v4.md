# Read-Only Cross-Check Audit #7 — Nav VLA v4 STOP-Collapse Recipe (`work_nav_e2e_vla`, Checkpoint `#57`)

## Role & Scope
Perform an independent, adversarial, **read-only** code audit of the Nav VLA v4 changes in `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/` (compared against Checkpoint `#53`, `7e3148d`).
Print your complete audit report directly to stdout (do NOT attempt to write files — you are running in `--read-only` mode, and the runner captures your stdout to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit7_nav_v4_recipe.md`).
Do NOT edit any code, do NOT run Git write commands, do NOT delete anything, and do NOT submit Slurm jobs.

## Files to Inspect
1. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/nav_dataset.py`
2. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/nav_policy.py`
3. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/spatial_v2_nav_bridge.py`
4. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/train_nav_vla.py`
5. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/eval_nav_closed_loop.py`
6. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/nav_policy_worker.py`
7. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/orchard_train_nav_vla.sh`
8. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/orchard_nav_s2_launch.sh`
9. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/orchard_eval_nav_launch.sh`
10. `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/test_nav_v4_stop_fix.py`

## Specific Adversarial Checks (Report Verified Bugs Only)
1. **FSDP2 GPU safety (`torch 2.6.0+cu124`, 4× H100, `gradient_checkpointing=True`):**
   - Check `run_open_loop_validation` (`train_nav_vla.py`): can padding/rank sync, `model.eval()` -> `model.train()`, `torch.no_grad()`, `torch.autocast`, or `all_gather_object` deadlock or OOM across 4 FSDP2 ranks?
   - Check `export_best_bundle`: does rank-0 `full_state_dict` gather run cleanly on ALL 4 ranks without deadlocking or corrupting FSDP2 training state/FP32 GDN tensors on subsequent steps (`step 251..2500`)? Does atomic `*.tmp` -> `os.replace` leave zero deletions and zero corrupt bundles on `/tmp`, and does the launcher upload `best_bundle/` safely alongside `final_bundle/`?
   - Check `spatial_v2_nav_bridge.py`: is the `out_norm` forward hook for `rem_dist_head` safe under FSDP2 + `gradient_checkpointing` + `torch.compile`/re-entrant or non-reentrant checkpointing? Does `rem_dist_head` receive gradients cleanly and save/load in `policy_weights.safetensors`?
   - Check the S2 STOP logit recovery from factorized log-probabilities in `bf16` (noted in `receipt_build_nav_v4_recipe.md` line 95): can `bf16` truncation/saturation produce `inf`/`nan` or zero gradient in `smoothed_stop_bce`?
2. **Data causality, soft-STOP & `1,9,3,3` sampler (`nav_dataset.py`, `train_nav_vla.py`):**
   - Does `compute_remaining_path_m` / `soft_stop_targets` leak ANY future visual/proprio features, or only compute supervision targets offline?
   - Are recovery shards (`_is_recovery=True`) cleanly masked (`rem_dist_valid = 0.0`, `is_soft_stop = False`)?
   - Verify `BalancedQuotaStepSampler` with `1,9,3,3` and `sample_stop_flags`: check that `move_head` still gets exact expert move labels (`1/2/3`) on soft-STOP non-terminal frames, that no episode leaks between train (`56` scenes) and `train_cal_dev` (`5` scenes), and that `1,9,3,3` works cleanly with `BATCH_SIZE=4, GRAD_ACCUM=4` (16/rank/step).
3. **Backward compatibility & zero breakage of v3 bundles:**
   - Do existing `N0`/`N1` v3 bundles (`nav_policy_config.json` without v4 keys) cold-load identically with zero unexpected/missing key errors?
   - Does `NAV_RECIPE=v3` (default) preserve exact v3 behavior?
4. **Calibration & `val_unseen` anti-leakage (`eval_nav_closed_loop.py`, `nav_policy_worker.py`, `orchard_eval_nav_launch.sh`):**
   - Check `--trace-stop-curve`: can ANY combination of flags run it on `val_unseen_600_s0` or `rand100`? Is the offline `SR(tau)` / `SPL(tau)` calculation mathematically identical to closed-loop `navrun` `vln_metrics` (especially `OSR`, `SPL`, `NE`, geodesic distance, path length, `stop_decision_mode` `"prob"` vs `"rem_dist"` vs `"prob_or_rem_dist"`)?
   - Check `--stop-threshold`, `--stop-rem-dist-m`, `--stop-decision-mode` forwarding, provenance in `summary.json`/`eval_meta.json`, and `MERGE_EQUAL_META_KEYS` enforcement across 4 workers.

## Output Format (under 100 lines)
- Verdict: `PASS` / `PASS WITH P1s` / `FAIL — P0s FOUND`
- Numbered findings strictly separated into `P0 (blocking / crash / deadlock / NaN / wrong-metric / leakage)` and `P1 (edge-case / hardening / telemetry)`, each citing exact `file:line` and concrete failure mode. Do NOT report speculative style nitpicks.
