# Receipt: Nav VLA v4 STOP-collapse recipe (lane `spatial_v2_v11/build_nav_v4_recipe`, 2026-11-30)

**Verdict.** The v4 recipe is built and backward compatible. Every new option defaults to v3, so existing N0/N1/Spatial-V2 bundles and launch commands behave exactly as before. All five test files pass on trinity-2-28 (CPU only, `CUDA_VISIBLE_DEVICES=""`, torch 2.11.0+cpu): **79/79 in p1cpu** (transformers 5.12.1, 677 s) and **79/79 in tf530** (transformers 5.3.0, 663 s). That is the 65 existing tests, unmodified, plus 14 new ones. The new code tar is live at `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst`; its re-download matches the work tree byte for byte. The v3 tar and `r2rce_g4_split_manifest.json` are unchanged. I ran no Git, Slurm, or GPU job, and I deleted nothing.

## What v4 changes (all opt-in; `NAV_RECIPE=v4` turns them on)

| Root cause (diag_n0_stop_collapse.md) | v4 fix | Where |
|---|---|---|
| 998 single-frame STOP labels, each replayed ~20× | Exact remaining GT path `rem_dist_m[t]` from the saved `positions`. Soft STOP target on clean GT frames with `rem_dist_m <= 1.0 m`. `action_gt` is unchanged, so the move head keeps the expert move label on those frames. The balanced sampler's STOP bucket draws from all soft-STOP frames. | `nav_dataset.py` (`compute_remaining_path_m`, `soft_stop_targets`, `stop_radius_m`, `sample_stop_flags`); `train_nav_vla.py` (`BalancedQuotaStepSampler(sample_stop_flags=…)`) |
| STOP head reads the polar-conditioned `h_dec` (r = 0 sentinel shortcut) | `stop_uses_polar_cond=False`: `stop_head(h)`, while `move_head` keeps `h_dec`. Spatial-V2's `FactorizedNavActionHead` already computes `stop_head(h)`, so this flag is recorded there as structurally `False`. | `nav_policy.py` (`NavActionHead`) |
| No dense goal-distance signal | `rem_dist_head(h)` (MLP d→d/2→1) regresses `log1p(rem_dist_m)` with SmoothL1, weight 0.5, masked by `rem_dist_valid` (0 for recovery shards and episodes without positions). Outputs: `pred_rem_dist_log` and `pred_rem_dist_m = expm1(max(pred, 0))`. | `nav_policy.py`; `spatial_v2_nav_bridge.py` (attached as `nav_action_head.rem_dist_head`, run by a forward hook on `out_norm`; no edit to the shared `spatial_v2` package) |
| Saturated STOP logits (−10.7) | `stop_label_smoothing=0.05` (targets in [0.05, 0.95]) | `nav_policy.smoothed_stop_bce` (both policies) |
| 3:2:2 turn-heavy quota | v4 default `BALANCED_BATCH_QUOTA=1,9,3,3` | both training launchers |
| No held-out signal or checkpoint | `--val-every 250`: open-loop pass on the `--exclude-scenes` episodes across all ranks. Every rank runs the same padded number of forwards; rows are pooled with `all_gather_object`. Metrics: terminal and ≤1 m STOP AUROC, rem-dist MAE, 3-way move accuracy, composite score. Each new best re-exports `best_bundle/` in place: weights go to `*.tmp`, then `os.replace`. | `train_nav_vla.py` (`run_open_loop_validation`, `export_best_bundle`); `metrics.jsonl` `"event": "val"` rows; `run_summary.json` `best_val_step` / `best_val_metrics` / `val_history` |
| STOP threshold never calibrated | `train_cal_dev` closed-loop eval plus `--trace-stop-curve`: STOP is suppressed, each step records `(step, stop_prob, pred_rem_dist_m, dist_to_goal_m, path_len_m)`, and the merge computes the exact offline `SR(τ)` / `SPL(τ)` / `NE(τ)` (`stop_calibration_curve` in `summary.json`). Grids: p_stop over 31 points (log 1e-4…1e-1, then 0.10…0.95); pred_rem_dist over 0.25…3.0 m. `--trace-stop-curve` raises `ValueError` unless the split role is `TRAIN_CAL_DEV_CALIBRATION_ONLY` and the key is not an eval split. The check runs before any simulator or worker start, in both the evaluator and `--merge-only`. | `eval_nav_closed_loop.py`, `nav_policy_worker.py` (`--stop-threshold`, `--stop-rem-dist-m`, `--stop-decision-mode prob\|rem_dist\|prob_or_rem_dist`, `--suppress-stop`) |

**New config fields.** These are in `NavPolicyConfig` and `SpatialV2NavConfig`, with v3 defaults: `stop_uses_polar_cond` (N0/N1 `True`; S2 structural `False`), `use_rem_dist_head=False`, `rem_dist_weight=0.5`, `stop_label_smoothing=0.0`, `stop_radius_m=0.0`, `stop_decision_mode="prob"`, `stop_rem_dist_m=1.0`. A bundle config without these keys cold-loads as v3. The rem-dist head is built last in `NavActionHead`, so every v3 parameter gets the same init under the same seed (tested). With `stop_radius_m=0` and `stop_label_smoothing=0`, the S2 bridge keeps the exact factorized NLL loss.

## Numbers from the real shards (trinity-2-28, `shards_train_10pct_s0`)

| split | episodes | frames | terminal STOP | soft STOP (≤1 m) | soft by expert label F / L / R |
|---|---|---|---|---|---|
| training (56 scenes) | 998 | 57,909 | 998 | **5,701** | 3,318 / 709 / 676 |
| train_cal_dev (5 scenes) | 84 | 4,840 | 84 | 463 | 273 / 49 / 57 |

The v4 run uses global batch 64, quota `1,9,3,3` (4 STOP-bucket draws per step) and 2,500 steps. That is 10,000 draws over 5,701 frames, about **1.75 reuses per STOP-bucket frame**; v3 reused each of its 998 frames about 20 times. The move buckets after soft-STOP removal are F/L/R = 33,885 / 9,339 / 8,984. Their 3.6 : 1 : 1 ratio is close to the 3 : 1 : 1 quota.

## Manifests

- `manifests/r2rce_g4_split_manifest.json`: untouched; sha256 `f164d97d…0b9dd9` (tested).
- New `manifests/r2rce_train_cal_dev_manifest.json` (+ `.sha256` `9e7741e7a2b62676564e8a59947e8062a3d22c0b356be6a1c8efeb82c2579237`):
  - Split `train_cal_dev`: 84 episodes in `train_10pct_s0` order, `raw_split: "train"`, `role: TRAIN_CAL_DEV_CALIBRATION_ONLY`, `ordered_id_sha256` `ac139568…1f17`.
  - 5 scenes, 4,840 GT frames.
  - Scene overlap is 0 with `val_unseen_600_s0`, `val_unseen_full`, `rand100`, `test`, and the 56 training scenes.
- Built by `build_train_cal_dev_manifest.py` from the frozen G4 manifest and R2R-CE `train.json.gz`. The script writes no timestamp, so a rebuild reproduces the same bytes (tested on 2-28).
- `train_cal_dev` closed-loop eval reuses the existing `gs://…/eval_assets/r2rce_train_cal_dev_eval_assets.tar.zst`.

## Tests (`/scratch/jjyeung/nav_v4_tests_20261130/iter2/` on trinity-2-28)

| check | result |
|---|---|
| p1cpu, transformers 5.12.1: `test_nav_e2e.py`, `test_nav_s2_bridge.py`, `test_nav_qwen35_fsdp2.py`, `test_nav_eval_orchard.py`, `test_nav_v4_stop_fix.py` | **79 passed**, 0 skipped (677 s) |
| tf530, transformers 5.3.0: same 5 files | **79 passed**, 0 skipped (663 s) |
| `bash -n` on the 3 launchers | rc 0 ×3 |
| `iter2/md5.txt` vs the trinity-2-18 work tree | identical |

The 14 new tests in `test_nav_v4_stop_fix.py` cover:
- Exact `rem_dist_m`, soft STOP, recovery masking and move-label preservation.
- The real-shard soft-STOP counts above.
- v3 bundle cold load and unchanged head init.
- v4 forward and backward. The STOP-to-`polar_cond_mlp` gradient is 0 in v4 and non-zero in v3.
- Cold-reload parity of exactly **0.0** on `stop_logit`, `move_logits`, `aux_polar` and `pred_rem_dist_log`.
- Label smoothing: the logit converges to log(0.95/0.05) instead of diverging.
- The Spatial-V2 v4 bridge: export and reload with 0.0 parity, 72/72 FP32 GDN and `da3_metric_exported=False`. A config/weights mismatch fails closed.
- AUROC against brute force, and the composite score.
- 2-rank gloo FSDP2 CLI runs with `--val-every 1` for N0 (qwen35) and Spatial-V2. Each checks `best_bundle/` with no leftover `.tmp`, `val_history`, and cold-reload parity on all heads.
- The `train_cal_dev` manifest.
- The offline curve against an independent navrun-formula implementation.
- `--trace-stop-curve` on the fake Habitat harness reproduces a real τ=0.5 run's SR/SPL/NE exactly. It is refused on `val_unseen_600_s0`, `rand100`, a forged role, and in `--merge-only`.
- The eval launcher with `SPLIT=train_cal_dev TRACE_STOP_CURVE=1`, `GCS_EVAL_ASSETS_TAR` and `STOP_*` overrides, plus refusal with `SPLIT=val_unseen_600_s0`.
- Dry runs of both training launchers: v3 argv carries no v4 flag; v4 argv carries every recipe default.

## Code tar

- `stage/nav_code_v4/nav_e2e_code_v4_fsdp2.tar.zst`
  - 158,538 B, sha256 `b15a1108184abb74da36b2bf89e542d2b3be325e2a9bf7884b830b56fcfaa7f8`.
  - 31 members: the v3 member list plus `build_train_cal_dev_manifest.py`, `test_nav_v4_stop_fix.py`, and the cal-dev manifest and its `.sha256`.
  - Owner 0/0, no `__pycache__` or `.pyc`.
- Uploaded single-stream through `gcloud_orchard.sh` to `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst` (+ `.sha256`). The script refuses if the object already exists.
- Re-download to `/tmp/verify_nav_v4_code/` on trinity-2-18:
  - `sha256sum -c` OK.
  - `zstd -dc | tar -tf -` rc 0 0.
  - The member list matches the pack list.
  - 27/27 files byte-match `/scratch/jjyeung/repo_distill_push/work_nav_e2e_vla/`.
- The v3 tar is unchanged before and after the upload: 134,262 B, 2026-11-30T05:59:32Z.
- Logs: `stage/nav_code_v4/upload_verify.log`; per-file diffs against the v3 snapshot: `stage/nav_code_v4/diffs/`.

## How to launch

The submit helper still defaults to the v3 tar, so pass `GCS_CODE_TAR`:

```
GCS_CODE_TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst NAV_RECIPE=v4 ARM=N0 \
  spatial_v2/orchard_submit_gcs.sh train_nav     # N1: ARM=N1; Spatial-V2: ... GCS_S2_BUNDLE_URI=... nav_s2
```

- The run uploads `final_bundle/` and, when validation ran, `best_bundle/` (with `best_val.json`).
- Calibrate on `train_cal_dev`: `SPLIT=train_cal_dev TRACE_STOP_CURVE=1 GCS_BUNDLE_URI=…/best_bundle … eval_nav`.
- Freeze the chosen τ with `update_bundle_stop_threshold`, or pass `STOP_THRESHOLD` / `STOP_DECISION_MODE`, before any `val_unseen_600_s0` run.

## Limits and open risks

- **GPU and H100 behavior is untested.** Everything above ran on CPU with tiny models and gloo. One validation pass covers 4,840 frames at batch 4 per rank, about 303 forwards per rank. If that proves slow, set `VAL_MAX_SAMPLES`, a fixed-seed subsample.
- **Each new best re-exports a full bundle on rank 0.** That is about 19 GB for N0/N1 and about 40 GB for S2 on `/tmp`. The GCS upload of `best_bundle/` doubles bundle storage per run.
- **The S2 STOP loss uses the decomposed STOP logit.** That logit is recovered from the factorized log-probabilities, which are cast to the compute dtype (bf16 under FSDP2). v3 already trains this way; label smoothing keeps the logits in the well-conditioned range.
- **The composite score weights are fixed by the brief** (0.5 / 0.3 / 0.2). Use them only for checkpoint selection on `train_cal_dev`.
- **rm_guard false positive.** It blocked a code-patch heredoc because it contained a Python variable named `rm`. It queued that command as row 838 in `PENDING_USER_COMMANDS.md`. I appended a note: that row deletes nothing and should only be ticked off.
- **One cosmetic warning remains** in the new test file: `float()` on a `requires_grad` tensor in the label-smoothing test. I left it so the packed tree matches the tested tree.
