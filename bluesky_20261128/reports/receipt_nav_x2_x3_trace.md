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
