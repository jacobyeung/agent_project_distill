# N0 STOP collapse: root-cause diagnosis (JOB 177638, val_unseen_600_s0)

Lane `spatial_v2_v11/diag_n0_stop_collapse`, 2026-11-30. Read-only, CPU-only. No code edits, Git, Slurm, or GPU. val_unseen numbers below are diagnostic only; nothing here selects a threshold or hyperparameter.

Analysis script and raw output: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/diag_n0_stop_work/ep_analysis.py`, `ep_analysis.out`.

## Verdict

The STOP head learned to recognize the exact terminal views of the 998 training episodes. It did not learn a general "goal reached" cue. Each terminal frame was replayed about 20 times. The frame one step earlier, about 0.25 m back or 15° rotated, carries the opposite label. Under those conditions the head can reach 99.7% training-window recall only by memorizing those views.

At eval the agent never reproduces those views. p_stop therefore stays at the negative-class level (median 0.00067, logit about −7.3) even when the agent stands within 0.25 m of the goal. Neither temperature nor threshold calibration can repair a ranking with AUROC 0.56. The fix belongs in training (Option B).

## 1. Quantitative findings

### 1a. 600-episode eval (`evalhab_n0_full600/episodes.jsonl`)

Quantiles are p10 / p25 / p50 / p75 / p90 / p95 / p99 / max.

| Metric | OSR = 1 (n = 218) | OSR = 0 (n = 382) |
|---|---|---|
| max_stop_prob | .00044 / .00054 / **.00071** / .00113 / .0053 / .020 / .76 / .89 | .00042 / .0005 / **.00067** / .00083 / .0014 / .0033 / .30 / .99 |
| mean_stop_prob | 9e-5 / 1e-4 / **1.2e-4** / 1.5e-4 / 2.0e-4 / 2.8e-4 / .0052 / .011 | 8e-5 / 1e-4 / **1.2e-4** / 1.5e-4 / 1.7e-4 / 2e-4 / .0021 / .0064 |
| min_pred_polar_r_m | .59 / .78 / **.99** / 1.10 / 1.16 / 1.20 / 1.27 / 1.31 | .73 / .92 / **1.04** / 1.13 / 1.18 / 1.21 / 1.31 / 1.36 |
| min_dist_to_goal_m | .10 / .21 / **1.01** / 1.92 / 2.31 / 2.54 / 2.83 / 2.99 | 3.87 / 4.81 / **6.31** / 8.21 / 10.8 / 12.6 / 14.9 / 21.0 |
| NE (m) | 1.10 / 2.11 / **3.53** / 6.48 / 9.69 / 12.5 / 17.2 / 24.9 | 4.92 / 6.50 / **8.62** / 12.3 / 15.7 / 20.3 / 28.2 / 33.6 |
| TL (m) | 13.1 / 14.9 / **18.3** / 22.5 / 28.0 / 30.4 / 33.9 / 36.1 | 6.7 / 11.5 / **15.1** / 19.2 / 23.5 / 25.7 / 34.5 / 35.8 |
| collision_rate | 0 / 0 / **0** / .009 / .033 / .071 / .30 / .58 (mean .017) | 0 / 0 / **0** / .014 / .18 / .58 / .99 / 1.0 (mean .070) |
| Action mix F / L / R / S | .392 / .319 / .289 / .0001 | .342 / .352 / .306 / .0001 |

- **Separability.** AUROC(max_stop_prob → OSR) = **0.563** and AUROC(mean_stop_prob → OSR) = **0.537**. AUROC(−min_pred_polar_r → OSR) = **0.579**, while AUROC(−shortest_m → OSR) = 0.658: episode length alone predicts OSR better than either head.
- **Rank correlations (Spearman).**
  - max_stop vs min_dist_to_goal: −0.13 (p = 0.001).
  - min_pred_polar_r vs min_dist_to_goal: +0.20.
  - max_stop vs min_pred_polar_r: **−0.46** (p = 3e-33). The two heads agree with each other but barely track true goal distance.
- **Near-goal passes.** 63 episodes (10.5%) came within **0.25 m** of the goal. Their median max_stop_prob is **0.00071**, the same as episodes that stayed far away. Only 1 of the 63 stopped, and only 11% ever exceeded p = 0.01. 109 episodes (18.2%) came within 1 m, and 2 of them stopped.
- **The 7 STOP emissions.** Steps 95–190 in scenes oLBMNvg9in8 ×4, QUCTc6BB5sX, x8F5xyUWy9e, and zsNo4HB9uLZ.
  - 2 succeeded (ep 844 at NE 1.61 m; ep 1403 at NE 1.49 m).
  - 1 had passed the goal earlier (ep 879: min_dist 0.42 m, but stopped at NE 11.9 m).
  - 4 stopped far from the goal (NE 6.4–13.7 m; min_dist 3.9–8.1 m).
  - Each STOP coincided with the polar head collapsing to r ≈ 0. Predicted r was ≤ 0.19 m in 6/7 cases, and exactly 0.0 in 3 cases, all three failures.
  - p_stop at these events was 0.53–0.99.
- **Per scene** (n / OSR / NE / coll / median max_stop):

  | Scene | n | OSR | NE | coll | median max_stop |
  |---|---|---|---|---|---|
  | 2azQ1b91cZZ | 82 | .39 | 8.3 | .052 | .00067 |
  | 8194nk5LbLH | 13 | .38 | 7.3 | .112 | .00088 |
  | EU6Fwq7SyZv | 43 | .28 | 6.9 | .093 | .00067 |
  | QUCTc6BB5sX | 83 | .25 | 11.2 | .052 | .00063 |
  | TbHJrupSAjP | 86 | .41 | 6.4 | .022 | .00069 |
  | X7HyMhZNoso | 46 | .46 | 6.8 | .042 | .00067 |
  | Z6MFQCViBuw | 52 | .44 | 12.6 | .006 | .00055 |
  | oLBMNvg9in8 | 58 | .28 | 6.8 | .121 | .00069 (SR .034) |
  | pLe4wQe7qrG | 6 | .50 | 4.7 | .036 | .00113 |
  | x8F5xyUWy9e | 33 | .39 | 6.9 | .137 | .00080 |
  | zsNo4HB9uLZ | 98 | .38 | 7.0 | .005 | .00070 |

  The collapse is uniform across all 11 scenes; no single scene causes it.
- **Episode length and wandering.**
  - 98.8% of episodes hit the 200-step cap.
  - Turns make up **64.0%** of eval actions. The expert data has 34.0% turns (train-split natural mix F/L/R/S = .642 / .174 / .167 / .017).
  - Mean TL is 16.8 m against a 8.8 m mean shortest path. OSR comes mostly from turn-heavy wandering that covers the area around the start, not from goal-directed stopping.

### 1b. Training (`nav_n0_full2500`, `nav_n1_full2500`; `window_confusion` every 50 steps, 800 samples per window)

Each step trains on a global batch of 64 with quota 1:3:2:2. That gives 8 STOP draws per step and **20,000 STOP draws over 998 unique STOP frames, about 20.0 reuses**. One pass over the STOP frames takes about 125 steps. By comparison, FORWARD frames are reused about 1.6× (60,000 draws over 37,203 frames) and turns about 4× (40,000 draws over about 9,900 frames each). STOP is memorized roughly 12× faster than FORWARD.

| Step | Passes over STOP frames | N0 STOP recall / precision | N1 STOP recall / precision |
|---|---|---|---|
| 50 | 0.4 | .06 / .13 | .06 / .17 |
| 100 | 0.8 | **.26 / .59** | **.25 / .58** |
| 200 | 1.6 | .43 / .58 | .47 / .64 |
| 500 | 4 | .77 / .83 | .78 / .82 |
| 1000 | 8 | .86 / .88 | .91 / .89 |
| 1500 | 12 | .99 / .97 | .99 / .96 |
| 2500 | 20 | 1.00 / 1.00 | 1.00 / 1.00 |

- **First step with STOP recall and precision both ≥ t.**
  - N0: 50% at step 300, 80% at 700, 90% and 95% at 1200 (≈ 9.6 passes), 99% at 1650 (≈ 13 passes).
  - N1: 50% at 250, 80% at 650, 90% at 950, 95% at 1400, 99% at 1950.
- **First-exposure recall.** Steps ≤ 125 are the closest thing to a held-out estimate, because each STOP frame is seen there for the first time. Recall there is only **6–26%**.
- **No held-out signal during training.** The 99.7% / 99.4% figure for the last quarter measures recall on replayed training frames. No validation pass runs during training, and no intermediate checkpoint exists. GCS `nav_e2e_N0_10pct_s17_k2500/` holds only `final_bundle`.
- **Sharp logits.** In the cold-reload receipt, the reference sample's STOP log-probability is −10.69.

## 2. Ranked root causes

1. **Memorized single-frame terminal STOP labels (primary).** Evidence: §1a near-goal passes, AUROC 0.56, §1b replay curve.
   - `nav_dataset.render_r2rce_shards` writes exactly one STOP label per episode: the GT terminal pose (`nav_dataset.py:297`).
   - Every preceding frame is labeled with a move, including frames about 0.25 m or 15° from the terminal pose that look almost the same.
   - Combined with about 20 reuses per STOP frame, the head separates "this episode's exact final view" from its immediate neighbours and fits the replay set (100% recall and precision).
   - Mechanism confirmed in code and metrics. The open-loop `train_cal_dev` test in §3 A0 is the decisive confirmation.
2. **Polar-head shortcut feeding the STOP head (secondary amplifier).**
   - The aux polar target at a STOP frame is the sentinel `[0, 0, 1]`, meaning r = 0 exactly (`nav_dataset.py:183-184`).
   - With `subgoal_cond_move=True`, the predicted polar vector feeds `h_dec`, which feeds the STOP head (`nav_policy.py:398-404`).
   - STOP therefore fires when the polar head hallucinates r ≈ 0 (Spearman −0.46; 6/7 STOPs had r ≤ 0.19 m), and the polar head is just as memorized (Spearman with true min_dist +0.20).
   - Verified in code. It is not a bug in itself; it couples two memorized heads.
3. **Quota-induced move prior (separate SR loss; not the STOP cause).**
   - Quota F:L:R = 3:2:2 against the natural 3.85:1.04:1. Unweighted cross-entropy learns the quota prior.
   - Eval turns are 64% against 34% in expert data. The agent wanders, which raises OSR by coverage and lowers goal-directed progress.
4. **Render-path shift (unverified, plausible secondary).**
   - Training frames: navrun renders at 512 px on GPU EGL, then PIL bilinear resizes to 256 and saves JPEG q90 (`nav_dataset.py:201-207, 262`).
   - Eval frames: rendered directly at 256 px with Mesa llvmpipe as a lossless array (`eval_nav_closed_loop.py:678`).
   - The shift touches every action. It cannot explain a STOP-specific collapse while the move head still produces 36% OSR.
   - Test cost: re-render the `train_cal_dev` GT poses (§3 A0b).
5. **Checked and ruled out.**
   - *Decision rule.* Training confusion uses the same `sigmoid(stop_logit) >= 0.5` rule as eval (`train_nav_vla.py:1022-1025` vs `nav_policy.py:1046`).
   - *BCE prior bias.* The 12.5% batch STOP rate is 7× the natural 1.72% per-step rate, so prior shift would make the model over-stop by about +2.1 logits. Eval shows the opposite: logit about −7.3 against a −1.95 batch prior. `pos_weight` would push the wrong way and cannot help.
   - *proprio_mode=none.* Zeroed identically in training and eval (`nav_policy.py:887-888`), so there is no mismatch. Losing odometry and progress cues may make STOP harder; that is a recipe question, not a bug.
   - *Camera.* height_m 1.25 and hfov 90 are identical: navrun `Config` defaults `height_m=1.25`, and eval passes hfov 90.
   - *History selection.* The same `select_causal_history_indices(..., 'hybrid_4g4r')` runs in both, with the same slot layout (valid frames first, mask after).
   - *Pipeline equivalence.*
     - `act_step_cached` calls the same `forward`, using per-frame ViT embeddings that are identical by construction.
     - `tokenize_instructions` uses the same prompt in both paths.
     - The cold-reload logit diff is 0.0.
     - Training already removes the previous action (`drop_prev_action`), and eval sets `prev_act=-1` at t = 0. Both give an all-zero action one-hot at t = 0.
6. **10% split size (contributing, not causal alone).**
   - 998 STOP labels across 56 scenes is small. `train_full` has 10,819 episodes, but those shards are not rendered.
   - Root cause 1 would persist with 10× data at about 2 reuses. That is less extreme memorization, but the label design is the same.

## 3. Remediation (all leak-free; selection uses only `train_cal_dev`)

`train_cal_dev` is the 84 held-out episodes in scenes 1LXtFkjw3qL, 5q7pvUzZiYa, 7y3sRwLe3Va, VFuaQ6m2Qom, and VLzqgDo317F (4,840 frames, 84 STOP frames). They are carved from `train_10pct_s0` and excluded from N0/N1 training.

What exists:
- **Frames:** already rendered with the training pipeline inside `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/datasets/r2rce_train_10pct_s0.tar.zst` (915 MB). No rendering is needed.
- **MP3D scenes:** the 5 scenes (455 MB of `.glb`) sit on trinity-2-28 at `/scratch/jjyeung/preserved_20261128/b15_vla/navrun_inputs/scenes/mp3d/`. They are not in the GCS eval-assets tar.
- **Bundles:** GCS holds only the N0/N1 `final_bundle`s (18.8 GB each).

**A0. Decisive open-loop test on N0 and N1 bundles.**
- The `calibrate` mode of `calibrate_and_overfit_v3.py` already evaluates complete `train_cal_dev` episodes and runs shuffled-RGB and shuffled-instruction ablations. A copy needs three changes:
  1. A log-spaced τ grid from 1e-4 to 0.9; the current grid of 0.05–0.95 misses the operating range.
  2. AUROC of p_stop for terminal vs non-terminal frames, and for frames ≤ 1 m from the goal vs all others.
  3. Writing to a copy of the bundle config. The current code overwrites `nav_policy_config.json` in place (`calibrate_and_overfit_v3.py:450`).
- Prediction if root cause 1 holds: terminal-frame p_stop median ≪ 0.5 and terminal AUROC < 0.7.
- Cost: about 15–20 min on 1 H100 per bundle (stage about 5 min, load about 2.5 min, about 5.6k frames forward at batch 4). Run N0 and N1 on two GPUs of one node.
- **A0b (optional render-shift test):** re-render the same 4,840 GT poses through the eval path (256 px, Mesa) on CPU and compare p_stop pose by pose. This adds about 20 min CPU plus about 10 min GPU.

**A. Threshold or temperature calibration on existing N0/N1 bundles (cheap, low ceiling).**
- Temperature scaling preserves ranking, so the eval AUROC of 0.56 sets a hard ceiling. Only 4.2% of eval episodes ever exceed p = 0.01. Expect at most a few points of SR. Option A cannot save N0/N1 for Stage-4b.
- If run, use the exact one-pass trick on `train_cal_dev` closed-loop. Run with STOP disabled (τ = 1), log per-step p_stop and geodesic distance, then compute SR(τ) offline for every τ. Under greedy decoding, the trajectory up to the first crossing p_stop ≥ τ is identical.
- Needs: a `train_cal_dev` assets tar (5 scenes plus train refs, built on trinity-2-28 like `build_on_2_28.sh`, about 10 min CPU), and an eval entry point that accepts this non-manifest list.
- Cost: about 15 min on 4 H100 (84 episodes × 200 steps at about 13 episodes/min plus about 5 min load).

**B. Training-recipe fix (recommended for N0, N1, and Spatial-V2 v1.1 Stage-4b; identical recipe across arms).** All targets come from `positions` and `headings` already stored in each shard, so no re-rendering is needed.
1. **Dense distance-to-goal supervision.** Add an auxiliary head regressing log1p(remaining GT path length) at every frame: 57.9k targets instead of 998.
   - STOP fires when predicted remaining distance < τ_d, or p_stop is trained with soft positives on frames whose remaining path is ≤ 1.0 m. That is the last 2–4 forward steps plus the final turns. Stopping there still lands well inside the 3 m success radius.
   - The move head keeps the expert move label on those frames.
2. **Drop the polar-r = 0 sentinel shortcut into STOP.**
   - Feed `stop_head` from `h`, not `h_dec`; or detach the polar conditioning on the STOP branch.
   - Keep `subgoal_cond_move` for the move head only.
3. **Bound replay.**
   - Use soft positives (about 4–6 per episode, about 5k positives), which brings STOP reuse to about 4×. Or lower the STOP quota to 1/16.
   - Add label smoothing ε = 0.05 on the STOP BCE so logits cannot saturate near −10.
   - Use logit adjustment on move logits at inference. The log(natural/quota) prior comes from train-split frequencies only: about +0.93 nats FORWARD vs turns. Alternatively, move the quota toward natural (e.g. 1:4:1.5:1.5).
4. **Held-out checkpoint selection.**
   - Run open-loop `train_cal_dev` every 250 steps: terminal-STOP AUROC, ≤1 m AUROC, distance-head MAE, move accuracy. This costs about 2 min on 4 GPUs, about 20 min total.
   - Keep the best weights in memory or on local disk (one 18.8 GB slot), and export only best and final.
   - Select τ_d by the one-pass closed-loop trick from Option A on `train_cal_dev`.
5. **Optional later:** render `train_full` (10× data, about 9 GB of shards; render time not measured here) to cut reuse further.

**Expected wall-clock on 4×H100 per arm:**
- Training: 2,500 × 4.885 s ≈ 3.4 h, the same as JOB 177444's 3.47 h including export.
- In-loop checks: about 0.35 h of `train_cal_dev` checks.
- Calibration: about 0.25 h for the `train_cal_dev` closed-loop τ_d.
- Final eval: about 0.8 h for the 600-episode closed-loop.
- **Total ≈ 4.8 h per arm.** N0 and N1 run in parallel on two nodes. Spatial-V2 v1.1 Stage-4b uses the same recipe; its per-step time follows its own Stage-4b smoke.
- Code to build: dataset target (remaining path length), head plus loss, STOP-input switch, in-loop `train_cal_dev` evaluator, and the one-pass τ sweep. All go in new files or a new code tar; existing frozen files stay untouched.

**Decisive tests and order:**
1. Run A0 on N0 and N1 now (about 20 min).
2. Build B in parallel. Launch as soon as B is built; do not wait on the A0 verdict.
3. Compare B with N0 on `train_cal_dev` closed-loop SR before spending the 600-episode eval.

**Risks:**
- Soft positives within 1 m teach slightly early stopping. That is acceptable at a 3 m radius; check premature-stop rate on `train_cal_dev`.
- 84 STOP episodes make τ estimates noisy, so use the distance head's continuous error as the primary selection metric.
- Render shift (root cause 4) would remain if real. A0b measures it.

**Rejected:**
- `pos_weight`: wrong direction (§2.5).
- Temperature scaling alone: preserves ranking.
- `min_stop_steps` guard: suppresses STOP and cannot create it.
- Threshold tuning on val_unseen: forbidden, and capped by AUROC 0.56 anyway.
