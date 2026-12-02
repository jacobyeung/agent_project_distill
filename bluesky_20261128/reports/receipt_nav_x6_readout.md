# Receipt: X6 read-out (counterfactual-instruction labels on X2)

Lane `spatial_v2_v11/nav_x6_readout`, trinity-2-18, 2026-12-02 13:22 to 13:30 EST. Paths are relative to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. All numbers come from 84 held-out training-scene episodes (`train_cal_dev`). No unseen-environment data was used. Each arm is one seed on 84 episodes, and paired intervals run about ±9 episodes. No second-seed noise floor exists yet.

## Verdict
**X6 misses its probe bar and keeps reaching, but it does not fix stopping and does not reach more goals than X2.**
- **(a) Rank-1 criteria: probe success NOT MET, kill not triggered, closed-loop bar met.** The P(own | own) − P(own | swapped) gap is 0.043 against a bar of 0.20. Oracle success is 51, inside X2 − 3 = 50.
- **(b) Reading rule: mismatch detection.** At the 46 decision frames, the matched partner's instruction and another scene's instruction produce the same turn-taking (0.674 against 0.652, +0.02 [−0.05, +0.10]). They also produce the same share of moves toward the partner's branch (0.674 and 0.674).
- **(c) Stopping fixed: no, 0 of 4 bars. Reaching kept: yes, 2 of 2 bars.**
- **(d) The question X6 was built for: no on both counts.** Failures that never come within 3 m rose from 31 to 33, and oracle success fell from 53 to 51 (paired −2 [−12, +8]).

## Fine-tune (job `179078`; from `logs/nav_v5_trace/x6_outcome/run_summary.json`, `metrics.jsonl` and `logs/nav_x6/x6_watch_status.txt`)
- **Job.** sacct COMPLETED 0:0, elapsed 00:58:21 (train 3326.0 s), on 4 GPUs. `JOB_RUNNING` 07:52 EST, `TRAIN_COMPLETE` 08:52:57 EST.
- **Steps.** 300 of 300, 0 non-finite steps, mean 8.854 s per step (X2: 8.77), peak 35.5 GiB.
- **Loss.** First 1.339, final 0.602, last-quarter mean 0.802 (action 0.757, remaining distance 0.056, polar 0.069).
- **Recipe.** X2 plus counterfactual pairs: every 8 micro-batches, move weight 4, table sha256 `c091c489...0bae70` (1,149 frames, 1,668 items). Rank 0 saw 150 counterfactual items and 150 twins, which makes 600 + 600 over 4 ranks, as designed. The decision-frame weight is off (1.0). The on-policy union is X2's: 150 episodes and 22,387 states.
- **Offline validation at step 300 (the best step).** Terminal-stop AUROC 0.882, near-1 m AUROC 0.911, remaining-distance MAE 2.08 m, move accuracy 0.664. X2 at step 300: 0.886, 0.916, 1.995 m, 0.650.
- **Traced bundle.** `final_bundle` (step 300), sha256 `a02e8d1f69476cdc1b72ee3d493423ec09b3abd5efb8d1e1eed8bdc9f55d621c`, 18,839,973,728 bytes. The cold-reload receipt passed with a max abs diff of 0.0. The probe's weights hash (`a02e8d1f6947`) matches it.

## Trace jobs (`general`, 1 GPU, evaluator v5t2, `GCS_BUNDLE_URI=.../nav_e2e_N0_v6cf_kf4_win60_cf8w4_s17_k300/final_bundle`; gate passed on X6's `TRAIN_COMPLETE`)
| position | job | state | node | episodes | parity: frames, move agreement (bar 0.92), PSNR dB | blank-ended |
|---|---|---|---|---|---|---|
| p0 (0-27) | 179223 | COMPLETED 0:0, 00:26:51 | community-3 | 28/28, 0 duplicates | 230, 0.9826, 45.05, pass | 0 |
| p1 (28-55) | 179269 | COMPLETED 0:0, 00:24:33 | community-3 | 28/28, 0 duplicates | 252, 0.9762, 45.64, pass | 0 |
| p2 (56-83) | 179277 | COMPLETED 0:0, 00:25:02 | community-3 | 28/28, 0 duplicates | 221, 1.0000, 44.86, pass | 0 |

- All 84 episodes are present, and the episode set matches X2's exactly.
- Every fetched `w0_parity_check.json` has `pass: true` and an empty `failed` list.
- Every `summary.json` and `eval_meta.json` reports 0 blank frames and 0 blank-ended episodes.
- No trace was resubmitted. Results were fetched with `stage/nav_x6/fetch_results_x6.sh` to `logs/nav_v5_trace/results/nav_x6t_p{0,1,2}_gen/`.

## Read-out (paired, STOP-suppressed 200-step traces)
Files in `logs/nav_v5_trace/`:
- `readout_x6_vs_s1250.{txt,json}` (reference `ref/s1250_v5t2_all84/episodes_union.jsonl`)
- `readout_x6_vs_x2.{txt,json}`, `readout_x6_vs_x5.{txt,json}`, `readout_x6_vs_v5.{txt,json}`
- `paired_outcomes_x6_vs_x2.txt`, `paired_outcomes_x6_vs_x5.txt`
- `diag_extra_x6.txt`, `fail_taxonomy_x6.txt`

| measure (bar) | X6 | walk rule on X6's paths | X2 | X5 | v5 | step 1250 |
|---|---|---|---|---|---|---|
| success, model's own stop rule | 24/84 | 25/84 | 30/84 (walk 33) | 21/84 (walk 28) | 25/84 (walk 25) | 18/84 (walk 18) |
| success minus walk rule (>= +5) | **−1** FAIL | - | −3 | −7 | +0 | +0 |
| SPL of the stop rule | 0.255 | 0.256 | 0.307 | 0.220 | 0.251 | 0.186 |
| stop AUROC, p_stop vs goal < 1 m (>= 0.80) | **0.687** FAIL | - | 0.735 | 0.732 | 0.749 | 0.697 |
| median goal distance at STOP (< 3 m) | **4.42 m** (67 stops) FAIL | - | 3.16 m (61) | 5.43 m (64) | 4.91 m (68) | 5.77 m (65) |
| Spearman, predicted remaining vs goal distance (>= 0.5) | **0.135** FAIL | - | 0.182 | 0.127 | 0.218 | 0.027 |
| oracle success, any step < 3 m (>= 50/84) | **51/84** pass | 51/84 | 53/84 | 45/84 | 57/84 | 37/84 |
| blocked share of forward actions (<= 30%) | **23.4%** pass | - | 29.5% | 30.5% | 25.0% | 53.4% |
| Spearman p_stop vs distance walked / vs goal proximity | 0.376 / 0.092 | - | 0.425 / 0.136 | 0.402 / 0.101 | 0.520 / 0.178 | 0.627 / −0.018 |
| median closest approach; collision rate; mean nDTW | 2.09 m; 0.195; 0.023 | - | 1.72 m; 0.258; 0.017 | 2.35 m; 0.275; 0.026 | 1.48 m; 0.201; 0.026 | 3.82 m; 0.505; 0.035 |
| forward share; turn start after a forward step | 0.651; 0.286 | - | 0.659; 0.328 | 0.662; 0.333 | 0.704; 0.152 | 0.865; 0.046 |

By `logs/nav_v5/pass_criteria.txt` (sha256 `9819cc90f629...`), X6's verdict is FAIL. It meets 2 of 6 criteria (SR >= 10, and blocked share <= 25% at 23.4%). Its stop AUROC of 0.687 is below that file's 0.70 fail line. X2, X5, v5 and step 1250 all sit at or above that line (step 1250 at 0.697).

### Paired outcomes (bootstrap 95% interval of the X6 − reference difference, in episodes: 10,000 resamples over episodes, seed 0)
| X6 against | model rule: fail->success / success->fail, difference [interval] | walk rule: up / down | oracle: up / down, difference [interval] |
|---|---|---|---|
| X2 | 9 / 15, −6 [−16, +4] | 4 / 12 | 11 / 13, −2 [−12, +8] |
| X5 | 11 / 8, +3 [−6, +12] | 5 / 8 | 13 / 7, +6 [−3, +15] |
| v5 | 10 / 11, −1 [−10, +8] | - | 11 / 17, −6 [−16, +4] |
| step 1250 | 12 / 6, +6 [−2, +14] | - | - |

- The model-rule intervals come from `readout_x23.py`.
- `paired_outcomes_t300.py` prints counts but no interval. I bootstrapped the oracle intervals in this lane (`logs/nav_x6/oracle_bootstrap_x6.txt`), with the same scheme as `readout_x23.py`: numpy `default_rng(0)`, 10,000 resamples, 2.5/97.5 percentiles, applied to the per-episode `min_dist_to_goal_m < 3` flags.
- Those flags match the `OSR` field (51, 53, 45, 57). The script reproduces X5's published −8 [−16, 0] against X2.

### How episodes end (model's own stop rule, first p_stop >= 0.5; walk rule in brackets)
| arm | success | stopped too early | stopped too late | stopped, never within 3 m | limit, reached but never stopped | limit, never within 3 m | failures never within 3 m |
|---|---|---|---|---|---|---|---|
| X6 | 24 [25] | 10 [21] | 13 [4] | 20 [26] | 4 [1] | 13 [7] | **33 of 60** |
| X2 | 30 [33] | 8 [17] | 10 [3] | 13 [19] | 5 [0] | 18 [12] | 31 of 54 |
| X5 | 21 [28] | 11 [14] | 11 [3] | 21 [25] | 2 [0] | 18 [14] | 39 of 63 |
| v5 | 25 [25] | 17 [26] | 13 [5] | 13 [16] | 2 [1] | 14 [11] | 27 of 59 |
| step 1250 | 18 [18] | 8 [14] | 10 [4] | 29 [30] | 1 [1] | 18 [17] | 47 of 66 |

## Instruction-use probe (job `179263`; `PROBE_RESULT x6` in `logs/nav_x6/status.txt`; `logs/nav_x6/probe_readout_x6.txt`; the same frames and partners for every arm)
| measure | X6 | X2 | X5 | X6 − X2 [95% CI] |
|---|---|---|---|---|
| move decisions changed by another scene's instruction | 0.2082 [0.1847, 0.2335] | 0.1712 | 0.1648 | +0.037 [+0.020, +0.054] |
| same, at turn starts | 0.278 | 0.211 | 0.211 | +0.067 [+0.030, +0.102] |
| P(own branch given own) / P(own branch given swapped), n = 46 | 0.326 / 0.283 (**gap 0.043**) | 0.348 / 0.217 (gap 0.130) | 0.500 / 0.326 (gap 0.174) | - |
| discordant own-only / swap-only, sign-test p | 8 / 6, 0.79 | 7 / 1, 0.07 | 9 / 1, 0.02 | - |
| move preference shifts toward the partner (dpref > 0) | 0.761 | 0.696 | 0.739 | - |
| subgoal shifts toward the partner | 0.739 | 0.826 | 0.870 | - |
| near-1 m stop AUROC with own / swapped instruction | 0.911 / 0.766 | 0.916 / 0.790 | 0.915 / 0.796 | - |
| evaluator-path swap check, flag agreement | pass, 0.970 | pass, 0.941 | pass, 0.970 | - |

### Reading rule (X6 receipt, cross-check item 2), applied as written
Script: `logs/nav_x6/reading_rule_x6.py`, output `logs/nav_x6/reading_rule_x6.jsonl`.
- **Inputs.** The probe's own rows. The decision frames are section C's 46 instances (offset 0, where own and partner instructions imply different moves) in 29 episodes. The other-scene rows are the sweep rows at the same (episode, step). At every one of these frames, the sweep's own-instruction choice equals the branch set's.
- **Statistics.** Turn means that the argmax move is left or right. Each interval is a paired bootstrap over episodes (10,000 resamples, seed 0).

| arm | turn: own / partner / other scene | partner − other [CI], discordant | toward partner's branch: partner / other scene |
|---|---|---|---|
| **X6** | 0.587 / **0.674 / 0.652** | **+0.022 [−0.047, +0.100], 2 / 1** | **0.674 / 0.674** (2 / 2) |
| X2 | 0.609 / 0.761 / 0.717 | +0.043 [−0.048, +0.152], 3 / 1 | 0.783 / 0.717 |
| X5 | 0.500 / 0.630 / 0.696 | −0.065 [−0.143, 0.000], 0 / 3 | 0.652 / 0.696 |

Pooled over ±2 frames (n = 224), X6 shows the same picture: turn-taking 0.491 against 0.473, +0.018 [−0.044, +0.091]; toward the partner's branch 0.509 against 0.482. **The two are equal.** Under the rule, X6's probe effect is mismatch detection, not route reading, and the closed-loop trace decides.

## Answers
**(a) Section C rank-1 criteria, stated before the test.**
- **Probe success: NOT MET.**
  - The first condition is met: dpref > 0 on 0.761 (bar 0.70), and subgoal toward the partner on 0.739 (bar 0.70).
  - The second condition fails: P(own | own) − P(own | swapped) = 0.326 − 0.283 = **0.043** against a bar of 0.20. This is below X2's 0.130 and X5's 0.174. The discordant sign test gives p = 0.79.
- **Probe kill (dpref and toward both <= 0.55): not triggered** (0.761, 0.739).
- **Closed loop (oracle success within −3 of X2's 53, floor 50): met**, at 51/84.

**(b) The reading rule.** Turn-taking at the 46 decision frames is 0.674 under the matched partner's instruction and 0.652 under another scene's instruction (+0.022 [−0.047, +0.100]; 2 frames differ one way and 1 the other). The share choosing the partner branch's move is 0.674 under both.
- The two are equal, so the effect is mismatch detection, not route reading.
- The wider instruction sensitivity agrees: the other-scene sweep changes 0.208 of move decisions against X2's 0.171, and 0.278 of turn starts against 0.211. That is a real rise, but it is a response to any foreign instruction, not to the partner's route.
- The closed-loop trace therefore decides, and it shows no gain (answers c and d).

**(c) The two questions every arm answers.**
- **Stopping fixed: no, 0 of 4 bars.**
  - success minus the walk rule on its own paths: −1 (24 against 25; bar >= +5)
  - stop AUROC: 0.687 (bar >= 0.80)
  - median distance at STOP: 4.42 m (bar < 3 m)
  - rank correlation of predicted remaining distance: 0.135 (bar >= 0.5)
- **Reaching kept: yes, 2 of 2 bars.**
  - oracle success: 51 of 84 (bar >= 50)
  - blocked share: 23.4% (bar <= 30%)

**(d) What X6 was built for.** The answer is no on both counts.
- Failures that never come within 3 m rose from X2's 31 to 33.
- Oracle success fell from 53 to 51, paired 11 up and 13 down, −2 [−12, +8].
- Median closest approach worsened from 1.72 m to 2.09 m.
- Both differences sit well inside the ±9-episode spread of one seed.

## Where X6's remaining failures sit
- 60 of 84 episodes fail.
- **33 never come within 3 m of the goal.** In 20 of them the policy stops, and in 13 it walks to the 200-step limit.
- **27 reach the goal and stop at the wrong time:** 10 too early, 13 too late, and 4 never stop.

Against X2, the never-reached failures shifted from walking to the limit (18 to 13) to stopping far away (13 to 20). The stop head is the weakest of the post-1250 arms: proximity correlation 0.09, AUROC 0.687, and a median stop at 4.42 m. Blocking fell (23.4% against 29.5%), and so did collisions (0.195 against 0.258). The policy also turns less readily after a forward step (0.286 against 0.328).

## Should counterfactual-instruction labels stay in a combined recipe?
Not as built. The labels raised the model's sensitivity to the instruction text: move changes under another scene's instruction rose from 0.171 to 0.208, and at turn starts from 0.211 to 0.278, both with intervals excluding 0. They kept reaching inside the rank-1 closed-loop bar (oracle 51 against 53).
- **What failed.** The branch gap fell from 0.130 to 0.043. By the pre-stated reading rule, the matched partner's route moves the policy no more than an unrelated instruction does. The model learned the shortcut the cross-check predicted: a mismatched instruction means turn. Since 1,592 of the 1,668 labels are turns, it did not learn to read which way the route goes.
- **Collateral cost.** In closed loop, X6 sits below X2 on success (−6 [−16, +4]) and has the weakest stop head so far (AUROC 0.687). This is plausible because the pairs mask STOP on items that share frames with their twins, though this lane did not test that cause.
- **What would fix it.** A version worth combining must break the mismatch cue. One option is to add, at the same frames, items whose foreign instruction comes from another scene with the label set to e's own move, so a mismatch alone no longer predicts a turn. Another is to require the partner's direction to be readable from the instruction's landmarks.
- **Recommendation.** Until then, a combined recipe should keep X2's base (on-policy data, history window and keyframe weight 4) without these labels.

Each arm is one seed on 84 episodes, with paired intervals of about ±9, and no second-seed noise floor exists yet.

## Files
- New:
  - `logs/nav_v5_trace/results/nav_x6t_p{0,1,2}_gen/` (fetched)
  - `logs/nav_v5_trace/x6_outcome/{run_summary.json, metrics.jsonl, TRAIN_COMPLETE, best_bundle_pointer.json}` (fetched from the run's GCS prefix)
  - `logs/nav_v5_trace/readout_x6_vs_{s1250,x2,x5,v5}.{txt,json}`
  - `logs/nav_v5_trace/paired_outcomes_x6_vs_{x2,x5}.txt`, `logs/nav_v5_trace/diag_extra_x6.txt`, `logs/nav_v5_trace/fail_taxonomy_x6.txt`
  - `logs/nav_x6/oracle_boot_x6.py`, `logs/nav_x6/oracle_bootstrap_x6.txt`, `logs/nav_x6/reading_rule_x6.{py,jsonl}`
  - this receipt
- Appended: `logs/nav_x6/status.txt` (`READOUT x6`).
- No job was submitted, held, released, cancelled or changed. Nothing was deleted.

## Tooling notes
- The trace watch's `parity=none-yet` field never updated, so I checked parity from the fetched files. Its `progress w0=26` lags the final 28.
- `paired_outcomes_t300.py` prints no interval, so I bootstrapped the oracle intervals in this lane with `logs/nav_x6/oracle_boot_x6.py`. Its output is `logs/nav_x6/oracle_bootstrap_x6.txt`.
- The trace `eval_meta.json` carries no weights hash. The bundle's identity rests on the `GCS_BUNDLE_URI` in the trace job scripts and on the probe's matching hash (`a02e8d1f6947`).
- The probe has no packaged comparison of turn-taking under the partner's instruction and under another scene's instruction. I computed it from `instrprobe_rows.jsonl.gz` with the probe's own `implied_move` and `move_choice` definitions.
