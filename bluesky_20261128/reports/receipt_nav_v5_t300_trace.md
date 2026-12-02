# Receipt: navigation fine-tune on on-policy data (job 178487), its trace on the 84 held-out episodes, and the read-out

Lane `spatial_v2_v11/nav_v5_finetune_sit_and_trace`, trinity-2-18, 2026-12-01 18:57-23:10 ET. Paths are relative to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`.

## Verdict
**NEITHER PASS NOR FAIL** by `logs/nav_v5/pass_criteria.txt` (fixed at 09:46 ET). One of six criteria passes (SR 25/84 >= 10/84); the explicit fail rule does not trigger (SR > 5/84, AUROC 0.749 >= 0.70). The model's own stop rule still ties the no-model "walk 8.76 m, then STOP" rule on the same trajectories (25 vs 25), as it did at step 1250 (18 vs 18).

## Fine-tune 178487 (`a15_nav5_t300`)
- Ran 18:54:09-19:54 ET on orchard-community-2 (4 H100), sacct `COMPLETED 0:0`, elapsed 01:00:07 of the 05:00:00 limit. 300 of 300 steps, 0 non-finite steps, mean 9.18 s/step, peak 35.5 GiB.
- Staging verified: init bundle READY step 1250, weights sha256 `7bf83fe6...f0cb`; on-policy shards s0/s1/s2 = 50/50/50 episodes, 7417/7500/7470 states, union = 150 manifest episodes, follower failures 0. Each batch: 2 demonstration + 2 on-policy samples per microbatch.
- Losses: first 1.594, final 0.621; last-quarter mean 0.604 (action 0.569, remaining distance 0.041, polar 0.059).
- Offline validation (demonstration paths, 4840 samples), step 300 vs step 1250: terminal-stop AUROC 0.888 vs 0.901; near-1 m stop AUROC 0.925 vs 0.921; remaining-distance MAE 1.876 m vs 1.952 m; move accuracy 0.714 vs 0.757. The best validation step was 250; the trace uses `final_bundle` (step 300), as the runbook fixes.
- Output: `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_e2e_N0_v5test_onpolicy_s17_k300/` (`TRAIN_COMPLETE`, `run_summary.json`, `final_bundle/`, `best_bundle/`); `final_bundle` sha256 (run_summary `bundle_sha256`) `6fa81586e683a66017c1982e036319adda655d4e752a3bbd548d683b7f640831`, 18.84 GB.
- Watch: `logs/nav_v5/t300_watch.sh`, status `logs/nav_v5/t300_watch_status.txt` (ends `WATCH_EXIT job 178487 ended`). Projected end held at ~20:05 ET throughout; no traceback, out-of-memory or stall line.

## Trace jobs (`general`, 1 GPU, code tar v5t2, positions 0-27 / 28-55 / 56-83)
| position | job | state | node | parity: frames, move agreement (bar 0.92), PSNR dB | blank-ended |
|---|---|---|---|---|---|
| p0 | 178863 | COMPLETED 21:01-21:28 | community-4 | 230, 0.9826, 45.05 | 0 |
| p1 | 178864 | FAILED 21:28-21:56, exit 7: `OSError: [Errno 28] No space left on device` at episode 27 of 28 | community-4 | - | - |
| p1 | 178937 (resubmission) | COMPLETED 22:05-22:33 | /tmp 5.6 TB free | 252, 0.9841, 45.64 | 0 |
| p2 | 178874 | FAILED 21:56 after 10 s, exit 1: launcher check `/tmp has only 67 GiB free (< 90 GiB required)` | community-4 | - | - |
| p2 | 178938 (resubmission) | COMPLETED 22:33-22:59 | /tmp 5.6 TB free | 221, 0.9864, 44.86 | 0 |

Community-4's `/tmp` was 99% full (5.8 of 5.9 TB), filled by other users' jobs on that node. Per RUNBOOK step 5 (infrastructure error) each failed position was resubmitted once with the same command (`go.sh <name> submit`). All parity checks passed with 4 episodes and no failed criterion; no episode ended on a blank frame. Job list: `logs/nav_v5_trace/jobs.txt`; watch status `logs/nav_v5_trace/t300_watch_status.txt` (watchdog `stage/nav_v5_trace/watch_t300.sh`, a copy of `watch_s1250.sh` retargeted to these names).

## Reference (step 1250, all 84 episodes on the v5t2 evaluator)
Job 178757 (positions 28-55) fetched and the reference rebuilt per `stage/nav_v5_trace/RUNBOOK_ADDENDUM_s1250.md`: `logs/nav_v5_trace/ref/s1250_v5t2_all84/episodes_union.jsonl` (sha256 `b59f9738...1119`). Its 28-55 rows equal the older build's traces 28/28 (0 disagreements, max |d p_stop| 0). Totals unchanged: model 18, walk rule 18, oracle 37 of 84; no episode changed against `s1250_mixed_v1` (`logs/nav_v5_trace/ref/s1250_v5t2_all84_vs_mixed_v1.txt`).

## Read-out (84 episodes, paired; `logs/nav_v5_trace/readout_t300.{txt,json}`, `paired_outcomes_t300.txt`)
| criterion (bar) | step 300 | result | step 1250 |
|---|---|---|---|
| SR, model's own stop rule (>= 10/84) | 25/84 | PASS | 18/84 |
| AUROC(p_stop, goal < 1 m) (>= 0.80) | 0.749 | FAIL | 0.697 |
| Spearman(predicted remaining distance, goal distance) (>= 0.5) | 0.218 | FAIL | 0.027 |
| median goal distance at STOP (< 3 m) | 4.91 m (68 stops) | FAIL | 5.77 m (65 stops) |
| blocked share of forward actions (<= 25%) | 25.04% | FAIL (by 0.04 points) | 53.4% |
| SR minus walk-8.76-m rule (>= +5 episodes) | +0 (25 vs 25) | FAIL | +0 (18 vs 18) |

| beside the criteria | step 300 | step 1250 | fail->success | success->fail |
|---|---|---|---|---|
| success, model's own stop rule | 25/84 | 18/84 | 15 | 8 |
| success, walk-8.76-m rule on the same trajectories | 25/84 | 18/84 | 14 | 7 |
| oracle success (any step within 3 m) | 57/84 | 37/84 | 26 | 6 |

Paired model-rule difference: +7 episodes, bootstrap 95% interval [-2, +16] episodes (10,000 resamples, seed 0). Extra diagnostics (`logs/nav_v5_trace/diag_extra_t300.txt`, all 16,800 traced steps per arm): rank correlation of p_stop with distance walked 0.519 (step 1250: 0.627), with goal proximity 0.177 (-0.018); median closest approach to the goal 1.48 m (3.82 m); mean per-episode collision rate 0.201 (0.505); mean nDTW 0.026 (0.035).

## What moved and what did not
**Getting stuck moved most.** The blocked share of forward actions fell from 53% to 25%, the collision rate from 0.51 to 0.20, and the policy now passes within 3 m of the goal on 57 of 84 episodes instead of 37. **Stopping moved a little but remains the bottleneck.** AUROC rose from 0.70 to 0.75, the remaining-distance rank correlation from 0.03 to 0.22, and p_stop now tracks goal proximity slightly (0.18) while still tracking distance walked more (0.52). The model's own stop converts 25 of the 57 near-goal episodes, exactly what the no-model walk rule converts on the same trajectories, so the stop head still adds nothing beyond distance walked. **Instruction following did not move** by any measure here: nDTW on the 200-step STOP-suppressed paths is near zero in both arms (0.026 vs 0.035), and the read-out has no direct instruction measure. The +7 success comes from better paths (fewer blocked moves), not from better stopping.

## Departures from the runbook
- Positions p1 and p2 each failed once on node community-4 (`/tmp` full) and were resubmitted once with the same command, as RUNBOOK step 5 allows.
- `fetch_results.sh` re-copied the reference file `logs/nav_v5_trace/ref/t3/{episodes.jsonl,summary.json}` from the same GCS object on each call (the runbook's script does this).
- New files: `logs/nav_v5/t300_watch.sh`, `stage/nav_v5_trace/watch_t300.sh`, `stage/nav_v5_trace/paired_outcomes_t300.py` (per-direction paired counts and oracle, from `compare_s1250_ref.outcome`), and the read-out outputs above.
