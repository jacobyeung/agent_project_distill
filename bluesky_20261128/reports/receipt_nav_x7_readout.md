# Receipt: X7 read-out (instruction-conditional STOP pairs on X2)

Lane `spatial_v2_v11/nav_x7_readout`, trinity-2-18, 2026-12-02 15:07 to 15:16 EST. Paths are relative to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. All numbers come from 84 held-out training-scene episodes (`train_cal_dev`). No unseen-environment data was used. **Each arm is one seed on 84 episodes**, and paired intervals run about ±9 episodes. The second seed of X2 (X2b, job `179458`, queued for tonight) is the first noise-floor measurement; until it lands no gap below can be called larger than run-to-run noise.

## Verdict
**X7 meets its own kill rule twice and fixes nothing in closed loop.**
- **(a) Reading rule (design section 5 and the addendum): KILL.** Own-rule success is 20 of 84 (kill at <= 27), and oracle success is 45 (kill at <= 50). All three success criteria and both threshold-free tests fail. The honest stop rule reaches 21 of 84 (bar 39), 2 below X7's walk rule (bar +5).
- **(b) Stopping fixed: no, 0 of 4 bars. Reaching kept: no, 0 of 2 bars.**
- **(c) What X7 was built for: no.** X7 comes within 3 m on 45 episodes and stops correctly on 20 of them (44%). X2 comes within 3 m on 53 and stops correctly on 30 (57%). Early stops fell from 8 to 7 and never-stops from 5 to 0, but late stops rose from 10 to 18.
- **(d) Probe:** the branch gap is 0.130, X2's value exactly, against a bar of 0.20. The STOP head now leans more on the instruction: the near-goal AUROC gap between own and another scene's instruction is 0.197 against X2's 0.126. Ground-truth recognition rose by only 3 (52 against 49; bar +8).

## Fine-tune (job `179133`; from `logs/nav_v5_trace/x7_outcome/run_summary.json`, `metrics.jsonl` and `logs/nav_x7/x7_watch_status.txt`)
- **Job.** sacct COMPLETED 0:0, elapsed 00:56:33 (train 3212.7 s), on 4 GPUs. `JOB_RUNNING` 08:50:25 EST, `TRAIN_COMPLETE` 09:46:06 EST.
- **Steps.** 300 of 300, 0 non-finite steps, mean 8.81 s per step (X2: 8.77), peak 35.5 GiB.
- **Loss.** First 1.572, final 0.637, last-quarter mean 0.788 (action 0.741, remaining distance 0.060, polar 0.066).
- **Recipe.** X2 plus STOP pairs: every 8 micro-batches, kind cycle K1, K2, K1, K3, table sha256 `b416c8fb...0425` (576 matches; frames K1 4,500, K2 2,981, K3 14,669). Rank 0 saw 75 K1, 38 K2 and 37 K3 swapped items plus 150 twins, which makes about 300/150/150 + 600 twins over 4 ranks, as designed. X6's counterfactual pairs are off. The on-policy union is X2's: 150 episodes and 22,387 states.
- **Offline validation at step 300 (the traced step).** Terminal-stop AUROC 0.869, near-1 m AUROC 0.904, remaining-distance MAE 2.19 m, move accuracy 0.661. X2 at step 300: 0.886, 0.916, 1.995 m, 0.650. The best validation step was 250 (composite 0.769 against 0.763); every arm traces the final bundle.
- **Traced bundle.** `final_bundle` (step 300), sha256 `68b9a710c86d56e62595484acf5cf67adc6c1757c2faa14ace3f23fd336b4276`, 18,839,973,728 bytes. The cold-reload receipt passed with a max abs diff of 0.0. The probe's weights hash (`68b9a710c86d`) matches it.

## Trace jobs (`general`, 1 GPU, evaluator v5t2, `GCS_BUNDLE_URI=.../nav_e2e_N0_v7sp_kf4_win60_sp8_s17_k300/final_bundle`; gate passed on X7's `TRAIN_COMPLETE`)
| position | job | state | node | episodes | parity: frames, move agreement (bar 0.92), PSNR dB | blank-ended |
|---|---|---|---|---|---|---|
| p0 (0-27) | 179316 | COMPLETED 0:0, 00:28:17 | community-4 | 28/28 | 230, 0.9913, 45.05, pass | 0 |
| p1 (28-55) | 179325 | COMPLETED 0:0, 00:27:33 | community-4 | 28/28 | 252, 0.9841, 45.64, pass | 0 |
| p2 (56-83) | 179377 | COMPLETED 0:0, 00:27:57 | community-4 | 28/28 | 221, 0.9864, 44.86, pass | 0 |

- All 84 episodes are present with no duplicates, and the episode set and order match X2's exactly.
- Every fetched `w0_parity_check.json` has `pass: true` and an empty `failed` list.
- Every `summary.json` and `eval_meta.json` reports 0 blank frames and 0 blank-ended episodes.
- No trace was resubmitted by this lane. The queue's first submission (10:32:38 EST) was refused by Orchard's `QOSMaxSubmitJobPerUserLimit`, and the queue itself resubmitted at 10:52 EST.
- Results were fetched with `stage/nav_x7/fetch_results_x7.sh` to `logs/nav_v5_trace/results/nav_x7t_p{0,1,2}_gen/`.

## Read-out (paired, STOP-suppressed 200-step traces)
Files in `logs/nav_v5_trace/`:
- `readout_x7_vs_s1250.{txt,json}` (reference `ref/s1250_v5t2_all84/episodes_union.jsonl`)
- `readout_x7_vs_x2.{txt,json}`, `readout_x7_vs_x6.{txt,json}`, `readout_x7_vs_x5.{txt,json}`, `readout_x7_vs_v5.{txt,json}`
- `paired_outcomes_x7_vs_x2.txt`, `paired_outcomes_x7_vs_x6.txt`
- `diag_extra_x7.txt`, `fail_taxonomy_x7.txt`

| measure (bar) | X7 | walk rule on X7's paths | X2 | X6 | X5 | v5 | step 1250 |
|---|---|---|---|---|---|---|---|
| success, model's own stop rule | 20/84 | 23/84 | 30/84 (walk 33) | 24/84 (walk 25) | 21/84 (walk 28) | 25/84 (walk 25) | 18/84 (walk 18) |
| success minus walk rule (>= +5) | **−3** FAIL | - | −3 | −1 | −7 | +0 | +0 |
| SPL of the stop rule | 0.195 | 0.232 | 0.307 | 0.255 | 0.220 | 0.251 | 0.186 |
| stop AUROC, p_stop vs goal < 1 m (>= 0.80) | **0.746** FAIL | - | 0.735 | 0.687 | 0.732 | 0.749 | 0.697 |
| median goal distance at STOP (< 3 m) | **5.83 m** (66 stops) FAIL | - | 3.16 m (61) | 4.42 m (67) | 5.43 m (64) | 4.91 m (68) | 5.77 m (65) |
| Spearman, predicted remaining vs goal distance (>= 0.5) | **0.163** FAIL | - | 0.182 | 0.135 | 0.127 | 0.218 | 0.027 |
| oracle success, any step < 3 m (>= 50/84) | **45/84** FAIL | 45/84 | 53/84 | 51/84 | 45/84 | 57/84 | 37/84 |
| blocked share of forward actions (<= 30%) | **31.1%** FAIL | - | 29.5% | 23.4% | 30.5% | 25.0% | 53.4% |
| Spearman p_stop vs distance walked / vs goal proximity | 0.375 / 0.172 | - | 0.425 / 0.136 | 0.376 / 0.092 | 0.402 / 0.101 | 0.520 / 0.178 | 0.627 / −0.018 |
| median closest approach; collision rate; mean nDTW | 2.38 m; 0.267; 0.021 | - | 1.72 m; 0.258; 0.017 | 2.09 m; 0.195; 0.023 | 2.35 m; 0.275; 0.026 | 1.48 m; 0.201; 0.026 | 3.82 m; 0.505; 0.035 |
| forward share; turn start after a forward step | 0.683; 0.281 | - | 0.659; 0.328 | 0.651; 0.286 | 0.662; 0.333 | 0.704; 0.152 | 0.865; 0.046 |

By `logs/nav_v5/pass_criteria.txt` (sha256 `9819cc90f629...`), X7 is NEITHER PASS NOR FAIL. It meets 1 of 6 criteria (SR >= 10), and its AUROC of 0.746 is above that file's 0.70 fail line.

### Paired outcomes (bootstrap 95% interval of the X7 − reference difference, in episodes: 10,000 resamples over episodes, seed 0)
| X7 against | model rule: fail->success / success->fail, difference [interval] | walk rule: up / down, difference [interval] | oracle: up / down, difference [interval] |
|---|---|---|---|
| X2 | 5 / 15, **−10 [−19, −2]** | 4 / 14, **−10 [−18, −2]** | 7 / 15, −8 [−17, +1] |
| X6 | 9 / 13, −4 [−13, +5] | 7 / 9, −2 [−10, +6] | 9 / 15, −6 [−16, +3] |
| X5 | 12 / 13, −1 [−11, +9] | - | 11 / 11, +0 [−9, +9] |
| v5 | 10 / 15, −5 [−15, +5] | - | 6 / 18, −12 [−21, −3] |
| step 1250 | 13 / 11, +2 [−8, +12] | - | - |

- The model-rule intervals come from `readout_x23.py`.
- `paired_outcomes_t300.py` prints counts but no interval. I bootstrapped the oracle and walk-rule intervals in this lane with the scheme of `readout_x23.py` (numpy `default_rng(0)`, 10,000 resamples, 2.5/97.5 percentiles).
  - Oracle: `logs/nav_x7/oracle_boot_x7.py`, a copy of `logs/nav_x6/oracle_boot_x6.py` with `x7` added to its directory map. Output `logs/nav_x7/oracle_bootstrap_x7.txt`. It reproduces X6's −2 [−12, +8] against X2.
  - Walk rule: `logs/nav_x7/walk_boot_x7.py`, the same pattern. Output `logs/nav_x7/walk_bootstrap_x7.txt`. It reproduces X5's −5 [−12, +2] against X2.
- Against the re-plan's bounds on the seed gap (lower 9 own, 8 walk, 9 oracle; upper 18, 10, 16), the own-rule loss of 10 lies beyond the lower bound with its interval below 0, and inside the upper bound. The walk-rule loss of 10 sits at the upper bound. The oracle loss of 8 lies within both bounds. X2b decides where between the bounds the floor lies.

### How episodes end (model's own stop rule, first p_stop >= 0.5; walk rule in brackets)
| arm | success | stopped too early | stopped too late | stopped, never within 3 m | limit, reached but never stopped | limit, never within 3 m | failures never within 3 m |
|---|---|---|---|---|---|---|---|
| X7 | 20 [23] | 7 [19] | 18 [3] | 21 [27] | 0 [0] | 18 [12] | **39 of 64** |
| X2 | 30 [33] | 8 [17] | 10 [3] | 13 [19] | 5 [0] | 18 [12] | 31 of 54 |
| X6 | 24 [25] | 10 [21] | 13 [4] | 20 [26] | 4 [1] | 13 [7] | 33 of 60 |
| X5 | 21 [28] | 11 [14] | 11 [3] | 21 [25] | 2 [0] | 18 [14] | 39 of 63 |
| v5 | 25 [25] | 17 [26] | 13 [5] | 13 [16] | 2 [1] | 14 [11] | 27 of 59 |
| step 1250 | 18 [18] | 8 [14] | 10 [4] | 29 [30] | 1 [1] | 18 [17] | 47 of 66 |

## Threshold-free tests and stop mechanics (`logs/nav_x7/consult_x7_readout.py`)
The script runs the X7 design lane's unchanged analyses on X7's traces and probe rows. It follows the pattern of `stage/nav_x7/consult_x3_x2probe.py`, but it sends the analyses' fixed output files to new names, so no existing file was written; the sha256 of `stop_ceiling_nested.json`, `stop_cause.json` and `stop_cause_extra.json` were checked unchanged afterwards. Outputs:
- `logs/nav_x7/stop_ceiling_x7.{txt,json}` and `stop_ceiling_nested_x7.json`
- `logs/nav_x7/x7_failure_classes.txt`
- `logs/nav_x7/stop_cause_x7.{txt,json}`
- `logs/nav_x7/x7_recognition_and_stops.txt`
- `logs/nav_x7/late_pass_1to3m_recognised_x7.txt`, from a separate inline count

The script's ground-truth recognition count reproduces the design lane's numbers: X2 49/11, v5 44/16 and step 1250 48/32.

| test | X7 | X2 | bar |
|---|---|---|---|
| nested leave-one-scene-out stop rule on the arm's own paths (family and parameters chosen on 4 scenes) | **21/84** (every fold picks `p_stop >= tau and walked >= k`) | 36/84 | >= 39 and >= walk + 5 (X7's walk rule: 23) |
| best single family, leave-one-scene-out / in-sample upper bound | 22 / 27 | 37 / 40 | - |
| closed-loop AUROC of p_stop for "within 1 m" inside walked bands 4-8 / 8-12 / 12-16 / > 16 m | 0.853 / **0.699** / **0.788** / 0.609 | 0.847 / 0.693 / 0.617 / 0.624 | 8-12 and 12-16 both up >= 0.05: +0.006 FAIL, +0.171 pass |
| ground-truth AUROC in the same bands, own instruction | 0.834 / 0.791 / 0.898 / 0.905 | 0.846 / 0.802 / 0.901 / 0.933 | - |
| episodes ever within 1 m; median p_stop at first arrival | 29; 0.341 | 36; 0.495 | - |
| median p_stop within 1 m, by walked 4-8 / 8-12 / 12-16 / > 16 m | 0.28 / 0.31 / 0.30 / 0.19 | 0.28 / 0.18 / 0.12 / 0.16 | - |
| share of p_stop >= 0.5 more than 5 m from the goal, by walked 0-4 / 4-8 / 8-12 / 12-16 / > 16 m | 0.00 / 0.04 / 0.10 / 0.05 / 0.10 | 0.00 / 0.02 / 0.09 / 0.05 / 0.09 | - |
| too-early stops at the STOP step: walked, detour, goal distance, walked/shortest (medians) | 7 stops: 4.6 m, 2.7 m (> 2 m in 4), 11.3 m, 0.48 | 8 stops: 5.9 m, 4.8 m (> 2 m in 6), 8.6 m, 0.66 | too-early >= 16 kills |
| too-late stops at the STOP step: walked (x shortest), goal distance | 18 stops: 15.9 m (1.68x), 5.8 m | 10 stops: 14.6 m (1.63x), 7.8 m | - |
| late or never-stopping failures whose closest approach lies at 1-3 m; their goals recognised on ground truth by the arm's own head | **10; 9** | 10; 6 | rank-3 test: >= 8 means the 1 m label radius binds |

## Instruction-use probe (job `179301`; `PROBE_RESULT x7` in `logs/nav_x7/status.txt`; `logs/nav_x7/probe_readout_x7.txt`; the same frames and partners for every arm)
| measure | X7 | X2 | X5 | X6 | X7 − X2 [95% CI] |
|---|---|---|---|---|---|
| move decisions changed by another scene's instruction | 0.1665 [0.1473, 0.1879] | 0.1712 | 0.1648 | 0.2082 | −0.005 [−0.022, +0.014] |
| same, at turn starts | 0.220 | 0.211 | 0.211 | 0.278 | +0.009 [−0.025, +0.044] |
| P(own branch given own) / P(own branch given swapped), n = 46 | 0.370 / 0.239 (**gap 0.130**) | 0.348 / 0.217 (gap 0.130) | 0.500 / 0.326 (gap 0.174) | 0.326 / 0.283 (gap 0.043) | - |
| discordant own-only / swap-only, sign-test p | 6 / 0, 0.031 | 7 / 1, 0.07 | 9 / 1, 0.02 | 8 / 6, 0.79 | - |
| near-1 m stop AUROC with own / swapped instruction (gap) | 0.904 / 0.707 (**0.197**) | 0.916 / 0.790 (0.126) | 0.915 / 0.796 (0.119) | 0.911 / 0.766 (0.145) | - |
| ground-truth recognition, own / swapped (max p_stop over the last 1 m >= 0.5) | **52 / 18** | 49 / 11 | 49 / 19 | 46 / 13 | - |
| p_stop >= 0.5 on frames > 5 m from the end, swapped instruction (shortcut check, bar <= 0.02) | 0.0062 | 0.0012 | 0.0008 | 0.0031 | - |
| evaluator-path swap check, flag agreement | pass, 0.960 | pass, 0.941 | pass, 0.970 | pass, 0.970 | - |

## Answers
**(a) X7's reading rule (`stage/nav_x7/x7_design.txt` section 5 and `stage/nav_x7/x7_reading_rule_addendum.txt`), applied as written.**
- **Success (all three needed): not met, 0 of 3.**
  - (i) The own rule must beat the walk rule on X7's paths by at least 5. It trails by 3 (20 against 23).
  - (ii) Own-rule success must reach 33. It reaches 20.
  - (iii) Closed-loop AUROC must reach 0.80. It is 0.746.
- **Kill (any one suffices): TRIGGERED twice.**
  - Own rule 20 <= 27.
  - Oracle 45 <= 50.
  - The third kill condition is not met: 7 too-early stops against a bar of 16.
- **Addendum (iv), threshold-free stopping: FAIL.** The nested rule reaches 21 of 84 against a bar of 39 (X2: 36), and it is −2 against X7's walk rule (bar +5).
- **Addendum (v), place separation net of odometry: FAIL.** The 8-12 m band is 0.699 (+0.006 over X2's 0.693; bar +0.05). The 12-16 m band is 0.788 (+0.171; passes). Both bands were required.
- **Mechanism.**
  - Ground-truth recognition rose by 3 (52 against 49; bar +8): **not met**.
  - The own-minus-swap near-1 m AUROC gap rose by 0.071 (0.197 against 0.126; bar +0.05): **met**.
- **Shortcut check: clean.** With another scene's instruction, the far-frame firing rate is 0.0062 (bar <= 0.02).
- **Early-stop watch: clean.** The 7 too-early stops fire after short walks (median 4.6 m, 0.48 of the shortest path) and 11.3 m from the goal. The "foreign instruction, early position" shortcut would show as more early stops; it does not.
- Since X7 meets none of the success criteria, the calibration-shift reading the addendum guards against does not arise.

**(b) The two questions every arm answers.**
- **Stopping fixed: no, 0 of 4 bars.**
  - success minus the walk rule on its own paths: −3 (bar >= +5)
  - stop AUROC: 0.746 (bar >= 0.80)
  - median distance at STOP: 5.83 m (bar < 3 m)
  - rank correlation of predicted remaining distance: 0.163 (bar >= 0.5)
- **Reaching kept: no, 0 of 2 bars.**
  - oracle success: 45 of 84 (bar >= 50)
  - blocked share: 31.1% (bar <= 30%)

**(c) What X7 was built for: no.**
- **Correct stops among reached goals.** X7 comes within 3 m on 45 episodes and stops correctly on 20 (44%). X2 comes within 3 m on 53 and stops correctly on 30 (57%).
- **Early stops** fell from 8 to 7.
- **Never-stops** fell from 5 to 0.
- **Late stops** rose from 10 to 18. In all 18, p_stop never reaches 0.5 within 3 m of the goal (median maximum 0.270).
- **Late or never stops together** rose from 15 to 18.
- **Passes at 1-3 m.** Ten of X7's late failures pass the goal at 1-3 m and never enter the 1 m label radius. X7's own head recognises 9 of those 10 goals on ground truth (X2: 6 of 10).
- **Arrival.** X7 reaches 1 m in fewer episodes (29 against 36), and its median p_stop on first arrival fell from 0.495 to 0.341.

**(d) Probe.**
- **Branch gap: below the bar.** P(own | own) − P(own | swapped) = 0.370 − 0.239 = **0.130** against a bar of 0.20. X2 has 0.130, X5 0.174 and X6 0.043. The discordant sign test gives 6 / 0, p = 0.031.
- **Move head unchanged.** Move changes under another scene's instruction match X2's (−0.005 [−0.022, +0.014]), as designed: swapped items train STOP only.

## Where X7's remaining failures sit
- 64 of 84 episodes fail.
- **39 never come within 3 m of the goal** (X2: 31). In 21 the policy stops far away, and in 18 it walks to the 200-step limit.
- **25 reach the goal and stop at the wrong time:** 7 too early, 18 too late and 0 never.

Reaching got worse with stopping. The walk rule on X7's own paths fell from 33 to 23 (−10 [−18, −2]). The blocked share rose to 31.1%, and the median closest approach worsened from 1.72 m to 2.38 m. The swapped items carry no move loss, so this loss of reach was not designed in. It may be one seed's draw (the oracle loss lies inside the seed-gap bounds), or it may come from the one demonstration slot in 16 that pairs replace; this lane did not test either cause.

## Should instruction-conditional STOP pairs stay in a combined recipe?
No, not as built. The pairs did part of what they were built for:
- The STOP head reads the instruction more: the near-goal AUROC gap between own and swapped instructions widened from 0.126 to 0.197.
- The firing near the goal no longer drops after long walks: median p_stop within 1 m at 12-16 m walked rose from 0.12 to 0.30, and the band AUROC rose from 0.617 to 0.788.
- The pairs added no shortcut and no early stops.

They did not make the head stop at the place.
- Ground-truth recognition rose by only 3 of 84.
- On first arrival p_stop fell (0.495 to 0.341), and late stops nearly doubled (10 to 18).
- The honest stop rule on X7's paths reaches 21 of 84, the lowest of the post-1250 arms.
- One reading fits these numbers, though this lane did not test it: the K2 items, which label route-end views under another instruction STOP 0, removed part of the final-view cue the head relied on, and nothing at the place replaced it.

The pairs also cost reach in this seed (oracle −8 [−17, +1], walk rule −10 [−18, −2]). A combined recipe should keep X2's base without them. What remains informative is the failure X7 left unchanged: 10 late failures pass the goal at 1-3 m, and X7's own head recognises 9 of those goals on ground truth. That is the case for the 2 m STOP radius on the policy's own states (`reports/nav_synthesis_seven_arms.md`).

Each arm is one seed on 84 episodes, and paired intervals run about ±9. The second seed of X2 (job `179458`, queued for tonight) is the first noise-floor measurement.

## Files
- New:
  - `logs/nav_v5_trace/results/nav_x7t_p{0,1,2}_gen/` (fetched)
  - `logs/nav_v5_trace/x7_outcome/{run_summary.json, metrics.jsonl, TRAIN_COMPLETE, best_bundle_pointer.json}` (fetched from the run's GCS prefix)
  - `logs/nav_v5_trace/readout_x7_vs_{s1250,x2,x6,x5,v5}.{txt,json}`
  - `logs/nav_v5_trace/paired_outcomes_x7_vs_{x2,x6}.txt`, `logs/nav_v5_trace/diag_extra_x7.txt`, `logs/nav_v5_trace/fail_taxonomy_x7.txt`
  - `logs/nav_x7/oracle_boot_x7.py`, `oracle_bootstrap_x7.txt`, `walk_boot_x7.py`, `walk_bootstrap_x7.txt`
  - `logs/nav_x7/consult_x7_readout.py`, `consult_x7_readout_run{1,2}.log` (run 1 measured detour without the clamp at zero progress that X2's earlier file used; run 2 clamps it and is the one reported)
  - `logs/nav_x7/stop_ceiling_x7.{txt,json}`, `stop_ceiling_nested_x7.json`, `x7_failure_classes.txt`, `stop_cause_x7.{txt,json}`, `x7_recognition_and_stops.txt`, `late_pass_1to3m_recognised_x7.txt`
  - this receipt, and `reports/nav_synthesis_seven_arms.md`
- Appended: `logs/nav_x7/status.txt` (`READOUT x7`) and `logs/nav_replan/status.txt` (`SYNTHESIS`).
- No job was submitted, held, released, cancelled or changed. Nothing was deleted.

## Tooling notes
- The trace watch's `parity=none-yet` field never updated, so I checked parity from the fetched files.
- The probe result was already in `logs/nav_x7/status.txt` (11:17 EST), so the probe section is complete.
- `paired_outcomes_t300.py` prints no interval, so I bootstrapped the oracle and walk-rule intervals in this lane.
- `stop_cause.py` and `stop_ceiling_nested.py` write to fixed paths. My consult script redirected those writes to new files rather than overwriting and restoring the files, which is what the X3 consult did.
- The ground-truth recognition count (max p_stop over the last 1 m) is not printed by any packaged script, so I computed it from `instrprobe_rows.jsonl.gz`; it reproduces the design lane's X2, v5 and step-1250 counts.
