# Receipt: X5 read-out (decision-frame weighting on X2)

Lane `spatial_v2_v11/nav_x5_readout`, trinity-2-18, 2026-12-02 10:33 to 10:37 EST. Paths are relative to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. All numbers come from 84 held-out training-scene episodes (`train_cal_dev`); no unseen-environment data was used.

## Verdict
**X5 meets its own pre-stated kill rule.** In closed loop it falls below X2 − 3 on both oracle success (45 against the bar of 50) and success (21 against 27). **Stopping fixed? No (0 of 4 bars).** **Reaching kept? No (0 of 2 bars).** **Did weighting decision frames make the policy reach more goals? No.** Failures that never come within 3 m of the goal rose from 31 to 39, and oracle success fell from 53 to 45 (paired: 5 gained, 13 lost, −8 [−16, 0]). On the probe, X5 reads the instruction slightly more at the 46 decision-point instances (P(own | own) − P(own | swapped) is 0.17 against X2's 0.13), but the share of turn-start decisions that change under another scene's instruction did not move (0.211 in both arms, +0.000 [−0.033, +0.031], against a bar of +0.05).

## Fine-tune (job `179072`, from `logs/nav_v5_trace/x5_outcome/run_summary.json`, `metrics.jsonl` and `logs/nav_x5/x5_watch_status.txt`)
- sacct COMPLETED 0:0, elapsed 00:58:07 (train 3318.7 s). RUNNING 05:12 EST, `TRAIN_COMPLETE` 06:07 EST, on 4 GPUs.
- 300 of 300 steps, 0 non-finite steps, mean 9.12 s per step, peak 35.5 GiB.
- Loss: first 1.246, final 0.856, last quarter 0.767 (action 0.721, remaining distance 0.061, polar 0.063).
- Recipe: X2 plus `decision_frame_weight=8.0` (`navx_decision_frames_train10pct.json`), with `keyframe_weight=4`, `history_window_max=60` and `history_window_prob=0.5`. The on-policy union is the same as X2's: 150 episodes and 22,387 states.
- Offline validation at step 300: terminal-stop AUROC 0.898, near-1 m AUROC 0.915, remaining-distance MAE 2.03 m, move accuracy 0.657 (X2 at step 300: 0.886, 0.916, 1.995 m, 0.650). The best validation step was 250 (weights `033969b4...a207`).
- Traced bundle: `final_bundle` (step 300), sha256 `e12f4cfda4a7333dfa186024442b31622affe068b7ef900ecbf6c43a83942a02`, 18,839,973,728 bytes. The cold-reload receipt passed with a max abs diff of 0.0.

## Trace jobs (`general`, 1 GPU, evaluator v5t2, `GCS_BUNDLE_URI=.../nav_e2e_N0_v6opdec_kf4_win60_dec8_s17_k300/final_bundle`; the gate passed on X5's `TRAIN_COMPLETE`)
| position | job | state | node | episodes | parity: frames, move agreement (bar 0.92), PSNR dB | blank-ended |
|---|---|---|---|---|---|---|
| p0 (0-27) | 179137 | COMPLETED 0:0, 00:24:34 | community-3 | 28/28, 0 duplicates | 230, 0.9870, 45.05, pass | 0 |
| p1 (28-55) | 179153 | COMPLETED 0:0, 00:24:39 | community-4 | 28/28, 0 duplicates | 252, 0.9722, 45.64, pass | 0 |
| p2 (56-83) | 179204 | COMPLETED 0:0, 00:24:26 | community-4 | 28/28, 0 duplicates | 221, 0.9819, 44.86, pass | 0 |

All 84 episodes are present. Every fetched `w0_parity_check.json` has `pass: true` and an empty `failed` list, and every `summary.json` reports 0 blank frames and 0 blank-ended episodes. The episode set matches X2's and v5's exactly. No trace was resubmitted. Results were fetched with `stage/nav_x5/fetch_results_x5.sh` to `logs/nav_v5_trace/results/nav_x5t_p{0,1,2}_gen/`.

## Read-out (paired, STOP-suppressed 200-step traces)
Files in `logs/nav_v5_trace/`: `readout_x5_vs_s1250.{txt,json}` (reference `ref/s1250_v5t2_all84/episodes_union.jsonl`), `readout_x5_vs_v5.{txt,json}`, `readout_x5_vs_x2.{txt,json}`, `paired_outcomes_x5_vs_x2.txt`, `paired_outcomes_x5_vs_v5.txt`, `diag_extra_x5.txt`, `fail_taxonomy_x5.txt`.

| measure (bar) | X5 | walk rule on X5's paths | X2 | v5 | step 1250 |
|---|---|---|---|---|---|
| success, model's own stop rule | 21/84 | 28/84 | 30/84 (walk 33) | 25/84 (walk 25) | 18/84 (walk 18) |
| success minus walk rule (>= +5) | **−7** FAIL | - | −3 | +0 | +0 |
| SPL of the stop rule | 0.220 | 0.290 | 0.307 | 0.251 | 0.186 |
| stop AUROC, p_stop vs goal < 1 m (>= 0.80) | **0.732** FAIL | - | 0.735 | 0.749 | 0.697 |
| median goal distance at STOP (< 3 m) | **5.43 m** (64 stops) FAIL | - | 3.16 m (61) | 4.91 m (68) | 5.77 m (65) |
| Spearman, predicted remaining vs goal distance (>= 0.5) | **0.127** FAIL | - | 0.182 | 0.218 | 0.027 |
| oracle success, any step < 3 m (>= 50/84) | **45/84** FAIL | 45/84 | 53/84 | 57/84 | 37/84 |
| blocked share of forward actions (<= 30%) | **30.5%** FAIL | - | 29.5% | 25.0% | 53.4% |
| Spearman p_stop vs distance walked / vs goal proximity | 0.402 / 0.101 | - | 0.425 / 0.136 | 0.520 / 0.178 | 0.627 / −0.018 |
| median closest approach; collision rate; mean nDTW | 2.35 m; 0.275; 0.026 | - | 1.72 m; 0.258; 0.017 | 1.48 m; 0.201; 0.026 | 3.82 m; 0.505; 0.035 |
| forward share; turn start after a forward step | 0.662; 0.333 | - | 0.659; 0.328 | 0.704; 0.152 | 0.865; 0.046 |

By `logs/nav_v5/pass_criteria.txt` (sha256 `9819cc90f629...`), X5 is NEITHER PASS NOR FAIL, meeting 1 of 6 criteria (SR >= 10).

### Paired outcomes (bootstrap 95% interval of the X5 − reference difference: 10,000 resamples over episodes, seed 0)
| X5 against | model rule: fail->success / success->fail, difference [interval] | walk rule: up / down | oracle: up / down, difference [interval] |
|---|---|---|---|
| X2 | 4 / 13, −9 [−17, −1] | 4 / 9 | 5 / 13, −8 [−16, 0] |
| v5 | 10 / 14, −4 [−13, +6] | 9 / 6 | 7 / 19, −12 [−22, −2] |
| step 1250 | 10 / 7, +3 [−5, +11] | - | - |

The oracle intervals were computed in this lane with the same resampling scheme (10,000 resamples, seed 0) over the per-episode `min_dist_to_goal_m < 3` flags, which match the `OSR` field (45 and 53).

### How episodes end (model's own stop rule, first p_stop >= 0.5; walk rule in brackets)
| arm | success | stopped too early | stopped too late | stopped, never within 3 m | limit, reached but never stopped | limit, never within 3 m | failures never within 3 m |
|---|---|---|---|---|---|---|---|
| X5 | 21 [28] | 11 [14] | 11 [3] | 21 [25] | 2 [0] | 18 [14] | **39 of 63** |
| X2 | 30 [33] | 8 [17] | 10 [3] | 13 [19] | 5 [0] | 18 [12] | 31 of 54 |
| v5 | 25 [25] | 17 [26] | 13 [5] | 13 [16] | 2 [1] | 14 [11] | 27 of 59 |
| step 1250 | 18 [18] | 8 [14] | 10 [4] | 29 [30] | 1 [1] | 18 [17] | 47 of 66 |

## Instruction-use probe (`logs/nav_x4/status.txt`, `PROBE_RESULT` lines; the same frames and partners for every arm)
| measure | X5 | X2 | X5 − X2 [95% CI] |
|---|---|---|---|
| move decisions changed by another scene's instruction | 0.1648 [0.1458, 0.1855] | 0.1712 [0.1523, 0.1916] | −0.0063 [−0.0188, +0.0064] |
| same, at turn starts | 0.2111 | 0.2111 | +0.0000 [−0.0329, +0.0311] |
| P(own branch given own instruction) / P(own branch given swapped instruction), n = 46 | 0.500 / 0.326 (gap 0.174) | 0.348 / 0.217 (gap 0.130) | - |
| move preference shifts toward the partner (dpref > 0) | 0.739 | 0.696 | - |
| subgoal shifts toward the partner | 0.870 | 0.826 | - |
| near-1 m stop AUROC with own / swapped instruction | 0.915 / 0.796 | 0.916 / 0.790 | - |
| evaluator-path swap check, flag agreement | pass, 0.970 | pass, 0.941 | - |

## Answers
**(a) Section C rank-2 criteria, stated before the test.**
- **Probe success: NOT MET.** It needs dpref >= 0.70 or toward >= 0.70 (0.739 and 0.870, met), *and* a turn-start change share up by at least 0.05 over X2 with a CI excluding 0. That share moved by +0.000 [−0.033, +0.031], so the second condition fails. X2 (0.696 / 0.826) and step 1250 (0.717 / 0.804) already sit at or near the dpref and toward bars, so those two bars do not separate the arms. The turn-start bar does, and X5 does not clear it.
- **Probe kill (dpref and toward both <= 0.55): not triggered** (0.739, 0.870).
- **Closed-loop kill (below X2 − 3 on oracle or success): TRIGGERED on both.** Oracle success is 45 against a floor of 50, and success is 21 against a floor of 27.

**(b) The two questions every arm answers.**
- **Stopping fixed: no, 0 of 4 bars.**
  - success minus the walk rule on its own paths: −7 (bar >= +5)
  - stop AUROC: 0.732 (bar >= 0.80)
  - median distance at STOP: 5.43 m (bar < 3 m)
  - rank correlation of predicted remaining distance: 0.127 (bar >= 0.5)
- **Reaching kept: no, 0 of 2 bars.**
  - oracle success: 45 of 84 (bar >= 50)
  - blocked share: 30.5% (bar <= 30%)

**(c) The question X5 was built for.** The answer is no on both counts.
- Failures that never come within 3 m of the goal rose from X2's 31 to 39. The paired counts are the oracle counts: 5 episodes newly reach 3 m and 13 no longer do, −8 [−16, 0].
- Oracle success fell from 53 to 45.
- Median closest approach worsened from 1.72 m to 2.35 m.

## Where X5's remaining failures sit
- 63 of 84 episodes fail.
- **39 never come within 3 m of the goal.** In 21 of them the policy stops; in 18 it walks to the 200-step limit.
- **24 reach the goal and stop at the wrong time:** 11 too early, 11 too late, and 2 never stop.

Against X2, the extra failures are reaching failures: "stopped, never within 3 m" grew from 13 to 21. The stop head ties to the goal no better than before (proximity correlation 0.10 against 0.14, AUROC 0.732 against 0.735) and fires farther out (median 5.43 m against 3.16 m). Turning behaviour is unchanged (a turn start follows a forward step at 0.333 against 0.328), so the extra weight did not change when the policy turns.

## Should decision-frame weighting stay in a combined recipe?
No. Weighting the move loss 8x on demonstration decision frames shifted the probe's branch preference at 46 decision-point instances (gap 0.13 to 0.17, still under the 0.20 bar rank 1 sets). It did not change how often turn-start decisions depend on the instruction. In closed loop it cost reaching and success against the identical recipe without it (oracle −8 [−16, 0], success −9 [−17, −1]), so it tripped its own kill rule. The weakness stated before the test fits this result: histories differ before the arrival edge, so the model can fit up-weighted decision frames by recalling the earlier route rather than by reading the instruction. Up-weighting those frames therefore spends gradient on memorized routes at the expense of the on-policy states that carry reaching. A combined recipe should keep X2's base (on-policy data, history window, keyframe weight 4) and drop the decision-frame weight. Rank 1 (X6) is the direct test of instruction use, because its counterfactual-instruction labels cannot be fit from history. This is one seed and one 300-step arm; the success interval against X2 excludes 0, and the oracle interval ends at 0.

## Files
- New:
  - `logs/nav_v5_trace/results/nav_x5t_p{0,1,2}_gen/` (fetched)
  - `logs/nav_v5_trace/x5_outcome/{run_summary.json, metrics.jsonl, TRAIN_COMPLETE, best_bundle_pointer.json}` (fetched from the run's GCS prefix)
  - `logs/nav_v5_trace/readout_x5_vs_{s1250,v5,x2}.{txt,json}`
  - `logs/nav_v5_trace/paired_outcomes_x5_vs_{x2,v5}.txt`
  - `logs/nav_v5_trace/diag_extra_x5.txt`
  - `logs/nav_v5_trace/fail_taxonomy_x5.txt`
  - this receipt
- Appended: `logs/nav_explore/x5_status.txt` (`READOUT x5`).
- No job was submitted, held, released, cancelled or changed. Nothing was deleted.

## Tooling notes
- `readout_x23.py` with no `--reference` defaults to `logs/nav_explore/results/x1250_all84/episodes_union.jsonl`, which is a different file (sha256 `1ef15959...`) from the brief's `logs/nav_v5_trace/ref/s1250_v5t2_all84/episodes_union.jsonl` (`b59f9738...`). Both give the same reference numbers (SR 18, walk 18, AUROC 0.697). The saved `readout_x5_vs_s1250` uses the brief's reference explicitly, as X2's read-out did.
- `paired_outcomes_t300.py` prints counts but no interval. The intervals in the paired table come from `readout_x23.py` (model rule) and from this lane's own bootstrap (oracle).
- The trace watch's `parity=none-yet` field never updated, so parity was checked from the fetched files instead.
