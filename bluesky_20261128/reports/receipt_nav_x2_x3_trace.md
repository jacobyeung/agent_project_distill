# Receipt: X2 and X3 navigation fine-tunes and their trace jobs (partial: traces queued, no read-out yet)

Lane `spatial_v2_v11/nav_x2_x3_trace_successor`, trinity-2-18, 2026-12-01 23:39 to 2026-12-02 01:35 ET. Paths are relative to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`.

## Fine-tunes (both 300 steps from the step-1250 bundle, 4 H100 on orchard-community-2)
| arm | job | sacct | elapsed | steps | mean step | loss first / final / last-quarter (action, rem-dist, polar) | offline val step 300: terminal-stop AUROC, near-1 m AUROC, rem-dist MAE, move acc | final_bundle sha256 |
|---|---|---|---|---|---|---|---|---|
| X2 (on-policy data + window 60 / keyframe x4) | 178970 | COMPLETED 0:0 | 00:56:31 | 300/300, 0 non-finite | 8.77 s | 1.246 / 0.796 / 0.755 (0.710, 0.059, 0.064) | 0.886, 0.916, 1.995 m, 0.650 | `47f055e9fa27e229d7db76b24ea8536012718c5f34fd67dac21be6897f8da3c2` |
| X3 (recovery data without the policy + same two changes) | 178971 | COMPLETED 0:0 | 00:56:00 | 300/300, 0 non-finite | 8.74 s | 1.729 / 0.855 / 0.893 (0.854, 0.047, 0.061) | 0.891, 0.904, 2.147 m, 0.675 | `044ffafb9824227a0fa7c474dde6425d27aace0161595df3a03fa719baa6bcf5` |

Start-up checks passed for both: init bundle READY step 1250, sha256 `7bf83fe6...f0cb`; nav_v6 flags `keyframe_weight=4 history_window_max=60 history_window_prob=0.5`; X2 on-policy union 150 episodes / 22,387 states; X3 recovery union 150 episodes / 22,500 states (stop targets about 29%); no traceback. Peak memory 35.5 GiB each. Best validation step 250 in both; the trace uses `final_bundle` (step 300). Outputs: `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v6op_kf4_win60_s17_k300/`, `.../nav_e2e_N0_v6dartt_kf4_win60_s17_k300/`; summaries copied to `logs/nav_explore/x{2,3}_outcome/`. Watch: `logs/nav_explore/x23_watch_status.txt` (ends `WATCH_EXIT both jobs ended`).

## Trace jobs (state at 01:35 ET)
- X2 p0 `179012`, p1 `179014`: submitted 00:35 / 00:41 ET, PENDING (QOSMaxJobsPerUserLimit: one running job per user on `general`, queued with other lanes' `a15_b1pe_*` and `a15_x4ip_*` jobs).
- X2 p2, X3 p0-p2: not yet submitted; `general` holds 5 of this user's jobs. A detached submitter submits them in that order as slots free.
- No read-out yet.

## X2 read-out (added 2026-12-02 04:55 ET by lane `spatial_v2_v11/nav_x2_readout`, trinity-2-18)

### Verdict
**Stopping fixed? No (0 of 4 bars).** **Reaching kept? Yes, narrowly (2 of 2 bars).** By `logs/nav_v5/pass_criteria.txt` X2 is NEITHER PASS NOR FAIL (1 of 6 criteria). X2's own stop rule now scores 30 of 84, but the no-model walk rule scores 33 on the same trajectories, so the stop head still adds nothing beyond distance walked. The +5 over v5 comes from the trajectories (walk rule 25 -> 33), not from stopping.

### Fine-tune (job `178970`, from `logs/nav_explore/x2_outcome/run_summary.json` and `job_178970.out`)
sacct COMPLETED 0:0, elapsed 00:56:31 (train 3196 s); 300 of 300 steps, 0 non-finite; mean 8.77 s per step; peak 35.5 GiB; loss first 1.246, final 0.796, last quarter 0.755 (action 0.710, remaining distance 0.059, polar 0.064); recipe `keyframe_weight=4 history_window_max=60 history_window_prob=0.5`; best validation step 250, traced bundle `final_bundle` (step 300), sha256 `47f055e9fa27e229d7db76b24ea8536012718c5f34fd67dac21be6897f8da3c2`, 18.84 GB.

### Trace jobs (`general`, 1 GPU, evaluator v5t2, `GCS_BUNDLE_URI=.../nav_e2e_N0_v6op_kf4_win60_s17_k300/final_bundle`)
| position | job | state | node | episodes | parity: frames, move agreement (bar 0.92), PSNR dB | blank-ended |
|---|---|---|---|---|---|---|
| p0 (0-27) | 179012 | COMPLETED 0:0, 00:29:30 | community-4 | 28/28, 0 duplicates | 230, 0.9609, 45.05, pass | 0 |
| p1 (28-55) | 179014 | COMPLETED 0:0, 00:29:14 | community-4 | 28/28, 0 duplicates | 252, 0.9762, 45.64, pass | 0 |
| p2 (56-83) | 179036 | COMPLETED 0:0, 00:24:01 | community-3 | 28/28, 0 duplicates | 221, 0.9819, 44.86, pass | 0 |

84 of 84 episodes, every parity check passed with no failed criterion, no blank frame seen, no resubmission needed. Results fetched with `fetch_results_x23.sh` to `logs/nav_v5_trace/results/nav_x2t_p{0,1,2}_gen/`; watch `logs/nav_v5_trace/x2_trace_watch_status.txt` (ends `WATCH_EXIT`).

### Read-out (84 held-out training-scene episodes, paired, STOP-suppressed 200-step traces)
Files: `logs/nav_v5_trace/readout_x2_vs_s1250.{txt,json}`, `readout_x2_vs_v5.{txt,json}`, `paired_outcomes_x2.txt`, `diag_extra_x2.txt`, `fail_taxonomy_x2.txt`.

| measure (bar) | X2 | walk rule on X2's trajectories | step 1250 | v5 |
|---|---|---|---|---|
| success, model's own stop rule | 30/84 | 33/84 | 18/84 (walk 18) | 25/84 (walk 25) |
| success minus walk rule (>= +5) | **-3** FAIL | - | +0 | +0 |
| SPL of the stop rule (computed, not in the read-out) | 0.307 | 0.344 | 0.186 | 0.251 |
| stop AUROC, p_stop vs goal < 1 m (>= 0.80) | **0.735** FAIL | - | 0.697 | 0.749 |
| median goal distance at STOP (< 3 m) | **3.16 m** (61 stops) FAIL | - | 5.77 m (65) | 4.91 m (68) |
| Spearman, predicted remaining vs goal distance (>= 0.5) | **0.182** FAIL | - | 0.027 | 0.218 |
| oracle success, any step < 3 m (>= 50/84) | **53/84** PASS | 53/84 | 37/84 | 57/84 |
| blocked share of forward actions (<= 30%) | **29.5%** PASS | - | 53.4% | 25.0% |
| Spearman p_stop vs distance walked / vs goal proximity | 0.425 / 0.136 | - | 0.627 / -0.018 | 0.520 / 0.178 |
| median closest approach; collision rate; mean nDTW | 1.72 m; 0.258; 0.017 | - | 3.82 m; 0.505; 0.035 | 1.48 m; 0.201; 0.026 |
| forward share; turn start after a forward step | 0.659; 0.328 | - | 0.865; 0.046 | 0.704; 0.152 |

### Paired outcomes (bootstrap 95% interval of the model-rule difference: 10,000 resamples, seed 0)
| X2 against | model rule: fail->success / success->fail, difference [interval] | walk rule: up / down | oracle: up / down |
|---|---|---|---|
| step 1250 | 19 / 7, +12 [+2, +22] episodes | 19 / 4 | 22 / 6 |
| v5 | 15 / 10, +5 [-5, +15] episodes | 11 / 3 | 10 / 14 |

### How episodes end (model's own stop rule, first p_stop >= 0.5; walk rule in brackets)
| arm | ends by STOP / at the 200-step limit | success | stopped too early (goal reached only later) | stopped too late (passed within 3 m before) | stopped, never within 3 m | limit, reached but never stopped | limit, never within 3 m |
|---|---|---|---|---|---|---|---|
| X2 | 61 / 23 | 30 [33] | 8 [17] | 10 [3] | 13 [19] | 5 [0] | 18 [12] |
| v5 | 68 / 16 | 25 [25] | 17 [26] | 13 [5] | 13 [16] | 2 [1] | 14 [11] |
| step 1250 | 65 / 19 | 18 [18] | 8 [14] | 10 [4] | 29 [30] | 1 [1] | 18 [17] |

### What X2 shows against v5
The random history window and keyframe weighting loosened the stop head's tie to distance walked (rank correlation 0.52 -> 0.43) and halved early stops (17 -> 8), which pulled the median STOP distance from 4.91 m to 3.16 m. They did not make p_stop track the goal: proximity correlation fell (0.18 -> 0.14), AUROC fell (0.749 -> 0.735) and the remaining-distance correlation fell (0.22 -> 0.18). The stops X2 no longer makes early turn into step-limit endings (16 -> 23) and late stops (10), so the walk rule converts more of the same paths (33) than the model does (30). Reaching held but slipped: oracle 57 -> 53 (10 gained, 14 lost), blocked share 25.0% -> 29.5%, and turn starts after a forward step doubled (0.15 -> 0.33). 31 of the 54 remaining failures never come within 3 m of the goal; 23 reach it and stop at the wrong time or not at all.

## X3 read-out: PENDING
Trace jobs `179047`, `179070`, `179079` (submitted 02:03, 03:30, 03:56 ET) finish about 06:20 ET; another lane reads them out.

## X3 read-out (added 2026-12-02 06:15 ET by lane `spatial_v2_v11/nav_x3_readout_x5_repair`, trinity-2-18)

### Verdict
**Stopping fixed? No (0 of 4 bars), and worse than X2 and v5 on every stopping bar.** **Reaching kept? No (1 of 2 bars): oracle success 44 of 84 misses the 50 bar; blocked share 28.3% passes.** By `logs/nav_v5/pass_criteria.txt` X3 FAILS (1 of 6 criteria; AUROC under 0.70). X3's stop rule scores 15 of 84 against the walk rule's 27 on the same trajectories. Stop-rich policy-free data (about 29% stop targets, 6,616 STOP states, 39% facing more than 90 deg off the route's final heading) do not move closed-loop stopping; they make the head fire more often and farther from the goal. Reaching fell partway back toward step 1250, as expected without on-policy data.

### Trace jobs (`general`, 1 GPU, evaluator v5t2, bundle `.../nav_e2e_N0_v6dartt_kf4_win60_s17_k300/final_bundle`, gate passed on its `TRAIN_COMPLETE`)
| position | job | state | node | episodes | parity: frames, move agreement (bar 0.92), PSNR dB | blank-ended |
|---|---|---|---|---|---|---|
| p0 (0-27) | 179047 | COMPLETED 0:0, 00:24:13 | community-3 | 28/28, 0 duplicates | 230, 0.9826, 45.05, pass | 0 |
| p1 (28-55) | 179070 | COMPLETED 0:0, 00:27:09 | community-3 | 28/28, 0 duplicates | 252, 0.9921, 45.64, pass | 0 |
| p2 (56-83) | 179079 | COMPLETED 0:0, 00:23:42 | community-3 | 28/28, 0 duplicates | 221, 0.9819, 44.86, pass | 0 |

84 of 84 episodes; every fetched `w0_parity_check.json` has `pass: true` and an empty `failed` list; every `summary.json` reports 0 blank frames seen. No resubmission. Results fetched with `fetch_results_x23.sh` to `logs/nav_v5_trace/results/nav_x3t_p{0,1,2}_gen/`; watch `logs/nav_v5_trace/x3_trace_watch_status.txt` (ends `all three terminal; all COMPLETED=1`, `WATCH_EXIT`).

### Read-out (84 held-out training-scene episodes, paired, STOP-suppressed 200-step traces)
Files: `logs/nav_v5_trace/readout_x3_vs_s1250.{txt,json}`, `readout_x3_vs_v5.{txt,json}`, `readout_x3_vs_x2.{txt,json}`, `paired_outcomes_x3.txt`, `diag_extra_x3.txt`, `fail_taxonomy_x3.txt`.

| measure (bar) | X3 | walk rule on X3's trajectories | X2 | step 1250 | v5 |
|---|---|---|---|---|---|
| success, model's own stop rule | 15/84 | 27/84 | 30/84 (walk 33) | 18/84 (walk 18) | 25/84 (walk 25) |
| success minus walk rule (>= +5) | **-12** FAIL | - | -3 | +0 | +0 |
| SPL of the stop rule | 0.176 | 0.283 | 0.307 | 0.186 | 0.251 |
| stop AUROC, p_stop vs goal < 1 m (>= 0.80) | **0.678** FAIL | - | 0.735 | 0.697 | 0.749 |
| median goal distance at STOP (< 3 m) | **8.74 m** (72 stops) FAIL | - | 3.16 m (61) | 5.77 m (65) | 4.91 m (68) |
| Spearman, predicted remaining vs goal distance (>= 0.5) | **0.080** FAIL | - | 0.182 | 0.027 | 0.218 |
| oracle success, any step < 3 m (>= 50/84) | **44/84** FAIL | 44/84 | 53/84 | 37/84 | 57/84 |
| blocked share of forward actions (<= 30%) | **28.3%** PASS | - | 29.5% | 53.4% | 25.0% |
| Spearman p_stop vs distance walked / vs goal proximity | 0.406 / 0.049 | - | 0.425 / 0.136 | 0.627 / -0.018 | 0.520 / 0.178 |
| median closest approach; collision rate; mean nDTW | 2.49 m; 0.219; 0.035 | - | 1.72 m; 0.258; 0.017 | 3.82 m; 0.505; 0.035 | 1.48 m; 0.201; 0.026 |
| forward share; turn start after a forward step | 0.677; 0.174 | - | 0.659; 0.328 | 0.865; 0.046 | 0.704; 0.152 |

Offline validation at step 300 (terminal-stop AUROC 0.891, rem-dist MAE 2.15 m) was as good as X2's; closed loop it is the worst arm. Offline stop metrics on recovery data do not predict closed-loop stopping.

### Paired outcomes (bootstrap 95% interval of the model-rule difference: 10,000 resamples, seed 0)
| X3 against | model rule: fail->success / success->fail, difference [interval] | walk rule: up / down | oracle: up / down |
|---|---|---|---|
| X2 | 4 / 19, -15 [-24, -6] episodes | 4 / 10 | 5 / 14 |
| v5 | 6 / 16, -10 [-19, -1] episodes | 9 / 7 | 5 / 18 |
| step 1250 | 10 / 13, -3 [-12, +6] episodes | 12 / 3 | 16 / 9 |

### How episodes end (model's own stop rule, first p_stop >= 0.5; walk rule in brackets)
| arm | ends by STOP / at the 200-step limit | success | stopped too early | stopped too late | stopped, never within 3 m | limit, reached but never stopped | limit, never within 3 m |
|---|---|---|---|---|---|---|---|
| X3 | 72 / 12 | 15 [27] | 16 [13] | 13 [4] | 28 [27] | 0 [0] | 12 [13] |
| X2 | 61 / 23 | 30 [33] | 8 [17] | 10 [3] | 13 [19] | 5 [0] | 18 [12] |

### What X3 shows against X2 (the data source, with the same two training changes)
The two training changes loosen the head's tie to distance walked equally in both arms (0.41 X3, 0.43 X2, against v5's 0.52), so that effect belongs to the window and keyframe changes, not to the data. The data source decides the rest. On policy-free recovery data the head stops more (72 against 61) and earlier (16 too early against 8), and p_stop no longer tracks the goal at all (proximity correlation 0.05, AUROC 0.678, remaining-distance correlation 0.08). The trajectories are also worse: oracle 44 against 53, median closest approach 2.49 m against 1.72 m, and the walk rule converts 27 against 33. Half of X3's failures (28 of 69) stop without ever coming within 3 m. The many off-heading STOP labels in X3's data did not make the head recognise the goal from other views in closed loop: X3 has the most off-heading stop labels and the weakest goal tracking.

## What the X2/X3 pair says a combined recipe needs
On-policy data carries both results the campaign has: reaching (oracle 53 against 44) and every closed-loop stopping gain (X2 beats X3 by 15 episodes, 19 to 4). Stop-rich policy-free data cannot replace it, and adding stop labels by volume makes the head fire more and earlier rather than at the goal. The random history window and keyframe weighting do one useful thing in both arms (less dependence on distance walked) and should stay. Neither data source makes p_stop track goal proximity (0.14 and 0.05), so a combined recipe needs on-policy states as its base plus a stop signal tied to the instruction's goal on the states the policy actually visits, rather than more STOP labels from states it never reaches. Recovery data lifted reaching above step 1250 (44 against 37) but below on-policy data (53), so it earns no place in the stop head and only a tested place in the action loss. That is the design X7 tests (instruction-conditional STOP pairs on X2, `logs/nav_x7/status.txt`).
