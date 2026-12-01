# Receipt: Orchard 178335, N0_v4 step 750, train_cal_dev 84-episode STOP-suppressed trace

## Integrity
- 84/84 episodes merged (duplicates 0), 5 scenes, split `train_cal_dev` (role TRAIN_CAL_DEV_CALIBRATION_ONLY), manifest sha256 9e7741e7...2579237, `EVAL_COMPLETE` present, max_steps 200, temperature 0.
- Live log: `BEST_BUNDLE_READY verified: step=750 policy_weights.safetensors sha256=a3998c2dda3e7fa373b1d9df53d64de7998cd195897f7aada3aa867ff0143fd8` (matches the snapshot hash). Note: `eval_meta.json` itself carries no weights hash; the match comes from the live log line (bundle dir `/tmp/a15_nav_evalhab_178335/stage/bundle`, arm N0, qwen35, 72 FP32 verified).
- Code tar (from submit record): `nav_e2e_code_v4_fsdp2.tar.zst` sha256 cc1aefc005f3dfcdc1d916629d2d119968f936561e0463a3685aa5af8a8df78a. Settings: stop suppressed, trace_stop_curve true, overrides all null, shipped rule prob (stop_decision_mode=prob, tau 0.5), Habitat Mesa CPU rendering, blank frames 0, 1 worker, 3094 s.

## Pre-stated rule (quoted from readout.sh, fixed 2026-12-01 03:20 ET)
> OFF THE FLOOR: >= 5/84 successes (>= 6.0%) at the bundle's own rule (prob, tau = 0.5). BORDERLINE: exactly 4/84. ON THE FLOOR: <= 3/84 at tau = 0.5. If tau = 0.5 is on the floor but the best in-sample tau reaches >= 5/84, call it "stopping is miscalibrated, not absent" ... not evidence v4 lifts val_unseen. Caveat: train_cal_dev scenes are held-out TRAINING-distribution scenes, likely easier than val_unseen.

Script verdict: **ON THE FLOOR (1/84 at tau 0.5)**; best in-sample p_stop tau reaches 10/84, so the script's secondary label "stopping miscalibrated, not absent" also triggers.

## Own rule (p_stop >= 0.5, each trace cut at first qualifying step)
| metric | value |
|---|---|
| success | 1/84 = 1.19% |
| oracle success (3 m, prefix to stop) | 33/84 = 39.29% |
| SPL | 0.0088 |
| NE all episodes | 10.20 m |
| goal distance at stop (28 stopped eps): mean / median | 11.12 / 10.53 m |
| stopped / ran to 200-step limit | 28 (33.3%) / 56 (66.7%) |
| stopped within 3 m | 1 |
| stopped early, never having entered 3 m | 13 (stop distance median 15.47 m, range 3.93 to 28.84 m) |
| entered 3 m, then stopped later outside it | 14 (stop distances 3.24 to 15.99 m, median ~9.7; 24 to 140 steps after first entry) |
Merge's own curve at tau 0.5 agrees (SR 0.0119, SPL 0.0088, OSR 0.3929).
Traced never-stop run: OSR 0.4167 (35/84 ever within 3 m), final NE 9.80 m, TL 24.17 m, 200 steps, collision_micro_fwd 0.420 (different definition from the v3 collision rate; not comparable), actions fwd 13756 / left 1309 / right 1735. Policy p50 156 ms.

## Stop curves (IN-SAMPLE on these same 84 episodes: upper bounds, not held-out)
| rule | best threshold | SR | SPL | stop rate | mean stop step |
|---|---|---|---|---|---|
| p_stop >= tau | tau 0.0562 | 10/84 = 11.9% | 0.116 | 0.905 | 29.4 |
| predicted remaining distance <= tau | 2.25 m | 9/84 = 10.7% | 0.077 | 0.524 | 82.0 |
| p_stop >= tau OR rem-dist <= tau | 0.1 / 0.5 m | 7/84 = 8.3% | 0.057 | 0.583 | 80.4 |
p_stop grid SR: tau 0.0316 and below 0.000 (stops at once everywhere); 0.0562 0.119; 0.1 0.083; 0.15 0.071; 0.2 0.048; 0.25-0.3 0.036; 0.35-0.4 0.024; 0.45 0.036; 0.5-0.65 0.012; 0.7-0.75 0.024; 0.8-0.95 0.012 to 0.012.
Rem-dist grid SR: 0.25 m 0.000; 0.5-0.75 0.012; 1-1.5 0.036; 1.75 0.060; 2 0.071; 2.25 0.107; 2.5 0.095; 2.75-3 0.083.
Caveat on the tau 0.0562 result: all 10 successes stop at steps 19 to 48 with start distances 5.8 to 10.6 m, i.e. it is an early-stop rule that works only on episodes where the agent is near 3 m early; p_stop at that level is near the global median (0.050), so it does not discriminate position.
Per-episode max p_stop: median 0.151, min 0.048, max 0.976; 28/84 episodes ever reach 0.5.

## What limits success (computed from episodes.jsonl `stop_trace`; script `readout_out/analyze.py`, output `readout_out/analyze_out.txt`)
- Episodes that ever enter 3 m at any step (ceiling for any stop rule): **35/84 = 41.7%** (no episode starts inside 3 m; median start distance 9.05 m).
- Closest approach (m): [0,1) 21; [1,2) 4; [2,3) 10; [3,5) 15; [5,8) 17; [8,12) 15; >=12 2. Median 3.67 m, mean 4.58 m.
- p_stop by position (all 84 episodes pooled): in-radius steps (1331): median 0.050, 1.4% at or above 0.5. Out-of-radius steps (15469): median 0.050, 1.3% at or above 0.5. No separation by distance to goal.
- Of the 35 episodes that enter the radius, only 5 have any in-radius step with p_stop >= 0.5; the per-episode maximum in-radius p_stop is below 0.25 in 28 of 35.
- 18 of 35 ever-inside episodes never stop at all under tau 0.5.

## Earlier recipe reference (different episode set: val_unseen_600_s0), from HANDOFF_DISTILL_ORCH_20261130_1521EST.md line 25
| arm | success | oracle success | collision |
|---|---|---|---|
| N0 v3 (jobs 177444/177638) | 0.33% | 36.33% | 5.07% |
| N1 v3 (jobs 177539/177644) | 1.50% | 40.67% | 5.49% |
Not comparable episode-for-episode; collision metric definition may differ from the 0.42 trace micro rate above.

## Commands
- Read-out (copy of readout.sh with the `ssh orchard sacct` line removed and the output dir moved to `readout_out/results`; no deletion lines existed): `bash logs/diag_nav_n0_v4_midrun_caldev/readout_out/readout_nossh.sh` (stdout saved in `readout_out/readout_stdout.txt`). Downloads via `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh storage cp` of summary.json, episodes.jsonl, eval_meta.json, EVAL_COMPLETE, w0_meta.json, live job .out/.err.
- Analysis: `/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -I -B logs/diag_nav_n0_v4_midrun_caldev/readout_out/analyze.py` (run from `readout_out/`).

## Closing
The numbers support: at its shipped rule, step-750 N0_v4 succeeds on 1/84 held-out training-scene episodes (below the pre-stated 5/84 bar), and the best stop threshold tuned on these same episodes reaches 10/84. Only 35/84 episodes ever come within 3 m, so reaching caps success at 41.7% before any stop rule, and p_stop does not separate in-radius from out-of-radius steps (median 0.050 both; 1.4% vs 1.3% at or above 0.5). Of 28 stops under the rule, 13 occur far from the goal without ever having been near, and 14 occur after passing through the radius. Inference, not shown by these files: that this is a mid-run snapshot (step 750 of 2500) and later steps may differ; that the stop head's validation AUROC (0.885 to 0.901) reflects ranking on teacher-forced states rather than closed-loop states, which would explain the gap.
