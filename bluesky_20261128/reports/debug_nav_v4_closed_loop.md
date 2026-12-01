# Debug: N0_v4 closed-loop failure (lane `spatial_v2_v11/debug_nav_v4_closed_loop`, trinity-2-18)

2026-12-01, 06:45-09:50 ET. Status: COMPLETE. The final best bundle was traced on 28 of the 84 episodes; its second third was cancelled while still queued (see Jobs run). Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`.

## Question
`N0_v4` step 750 separates stop from non-stop on held-out `train_cal_dev` frames from ground-truth trajectories (stop AUROC about 0.9), yet on 84 closed-loop episodes from the same five scenes it succeeds once (1/84), and its stop probability is the same inside and outside the 3 m radius (median 0.050 both). Why, and what is the smallest experiment that would show a fix works closed-loop?

## Answer (cause as far as tests establish it)
Three separable causes. The first decides stopping, the third decides reaching, and the second is a harness bug that touches every closed-loop number measured so far.
1. **The STOP and remaining-distance heads learned elapsed progress, not arrival (H-f confirmed; primary cause of the stop failure).** On the demonstrations, distance walked alone ranks the STOP labels of the exact validation frames with AUROC 0.86 (model 0.885 / 0.90), so the open-loop selection metric could not see the shortcut. Removing the long-range history anchors from the input drops the model's own stop AUROC on ground-truth frames from 0.905 to 0.616 while move accuracy stays unchanged. In closed loop, predicted remaining distance follows distance walked (Spearman -0.60 native, -0.69 corrected), not distance to goal (about 0), and keeps falling while the agent walks away from the goal. With training-matched frames, the stop head fires after about one demonstration's worth of walking (median 1.17 of the ground-truth path length; median 11.7 m walked against a typical 10.2 m), a median 9.2 m from the goal, and not in step with each episode's own length.
2. **The closed-loop evaluator feeds the model different frames from training (H-a2 confirmed; a harness bug, contributing).** It renders natively at 256 px; the training frames were rendered at 512 px, PIL-bilinear resized to 256 and JPEG q90 encoded. Everything else that reaches the model is identical. Replaying the 84 ground-truth trajectories through the evaluator's own path, the policy changes 17% of its move decisions, stop AUROC falls from 0.90 to 0.79, and the stop-only ceiling at the shipped rule halves (21/84 to 9/84). Fixing it raises closed-loop stop separation but not success (X1).
3. **Reaching fails on its own: absorbing collision loops.** 49/84 episodes never come within 3 m. 48 of them get stuck pressing forward into an obstacle (first at median step 34) and never recover; 42% of all forward actions are blocked, 61% with corrected frames. In closed loop the move head almost never turns (90% forward with corrected frames). It also ignores the instruction: with another trajectory's instruction it makes the same move decision on 96.5% of ground-truth frames, at unchanged accuracy.

More training does not fix it (H-d rejected). The final best bundle (step 1250) succeeds on 6/28 with corrected frames, against 2/28 for step 750 on the same episodes. A model-free "stop after walking 8.76 m" rule gets the same 6/28 on its trajectories, and its closed-loop stop separation is lower (AUROC at 1 m 0.58 vs 0.69).

## Hypotheses and refuting observations (written 06:45 ET, before any test; unchanged)
| id | hypothesis | observation that REFUTES it | cheapest test |
|---|---|---|---|
| H-a | Harness mismatch: the closed-loop evaluator builds model inputs (frames, history order/count, mask, image size/preprocessing, instruction text, proprioception, early-step history, action-label order) differently from the training dataset. | Line-by-line comparison finds no difference that reaches the model, AND a teacher-forced replay of ground-truth trajectories through the evaluator's input path gives the same stop logit, move logits and remaining distance as the training-side code for the same frames (abs logit difference < 0.05 on rendered-vs-stored frames once rendering differences are separated). | Code comparison (files); then a 1-GPU replay job. |
| H-a2 | Simulator mismatch: Habitat in the evaluator (camera height, HFOV, resolution, step size, turn angle, renderer) differs from how the training frames were produced. | Training frames were rendered with the same sensor and action settings, and a Habitat re-render of a ground-truth pose matches the stored training frame. | Config comparison (files); pixel comparison in the replay job. |
| H-b | Inputs are built correctly, but the policy's own rollouts leave the demonstration distribution (off-path views, its own turning histories), so the stop head has nothing to go on. | Replay of ground-truth trajectories through the evaluator path ALSO fails to separate stop (then the shift is not caused by rollouts); or closed-loop steps that stay on/near the ground-truth path separate no better than off-path steps. | Replay job; trace split by on/off path if positions exist. |
| H-c | Stop target is defined on remaining ground-truth path length <= 1.0 m, so the head fires only in a small region the policy rarely reaches; "inside 3 m" is the wrong place to look. | Closed-loop steps within 1 m of the goal (21 episodes reach it) show the same stop probability as steps over 5 m away. | Trace binning (files). |
| H-d | The snapshot is early (step 750 of 2,500). | Validation metrics are already on their plateau at step 750 AND the final bundle's closed-loop trace looks the same (no separation, success <= 3/84). | Validation history (files); final-bundle trace job. |
| H-e | The trace-and-cut read-out (stop suppressed, success computed by cutting at the first step with p_stop >= 0.5) differs from true closed-loop stopping. | Code shows the suppressed run takes the same actions and builds the same inputs as the real rule up to the first qualifying step. | Code reading (files). |
| H-f | Progress shortcut: on demonstration paths, remaining distance and "stop now" are fully predictable from elapsed progress (history length, steps or distance travelled, instruction length), so the heads learned progress, not place; open-loop validation on ground-truth paths cannot tell the two apart. | In closed-loop traces, predicted remaining distance follows true distance to goal at least as well as it follows elapsed steps or distance travelled (partial correlation), and p_stop does not rise with elapsed progress far from the goal. | Regression on the per-step trace (files). |

## Results per hypothesis
| id | test run | result | verdict |
|---|---|---|---|
| H-a | Code comparison (table E0b); replay R1 path B: training shard frames through the evaluator's worker vs the training validation code | Stop-logit difference median 0.000 (p90 0.008), move agreement 0.999, remaining distance identical (917 frames) | **Refuted**: model input construction and model path are identical |
| H-a2 | Replay R1 paths C and D; pixel comparison | Native 256 px frames: PSNR 29.9 dB vs training frames, move agreement 0.829, stop AUROC 0.79 vs 0.90. Habitat 512 px + training resize/JPEG: PSNR 44.9 dB, stop-logit difference 0.000 (p90 0.016), agreement 0.996 | **Confirmed, narrowly**: render size and post-processing differ; camera, actions and renderer do not matter |
| H-b | GT replay (R1) vs closed loop | Ground-truth frames separate (0.90 training frames, 0.79 evaluator frames); own rollouts do not (0.59 native; 0.65 corrected, step 750; 0.58 final bundle) | **Holds as a consequence of H-f** (progress and position coincide only on demonstrations), plus collision states absent from demonstrations |
| H-c | Trace binning by true distance | p_stop median 0.052 at 0-1 m vs 0.049 beyond 5 m; at closest approach (median 0.32 m) 0.053 | **Refuted** |
| H-d | Validation history; X2 = final best bundle (step 1250), corrected evaluator, paired with X1 | Validation flat from step 250; closed loop 6/28 vs 2/28, but AUROC(1 m) 0.584 vs 0.694 and a no-model walk-8.76-m rule also gets 6/28 | **Rejected as the cause** (pre-stated AUROC bar 0.75 not met) |
| H-e | Code reading (`decide_stop`, worker, evaluator loop); 178335 merge curve | Suppressed and real runs take the same move argmax and see the same frames until the first p >= tau step | **Refuted** |
| H-f | Trace regressions; training-label statistics; R1 ablations; X1 | Remaining distance tracks distance walked (rho -0.57 native, -0.69 corrected) not goal distance (about 0); falls when walking away; progress-only AUROC 0.86 on the validation frames; no anchors -> stop AUROC 0.62; corrected-frame stops at 1.17 of ground-truth length walked, 9.2 m from the goal; h encodes distance walked (rho 0.70) more than goal distance (0.23) | **Confirmed** |

## Evidence

### E0. Settings actually loaded
- Step-750 bundle `nav_policy_config.json` (copy `stage/debug_nav_v4/step750_cfg/`): history 8 frames, hybrid_4g4r, proprio_mode none, drop_prev_action, factorized STOP head, stop_uses_polar_cond false, rem-dist head, stop_radius 1.0 m, label smoothing 0.05, 256 px, 96 text tokens, the same as the v4 launcher defaults (`orchard_train_nav_vla.sh:59-90`). The v4 code tar (sha256 cc1aef...) holds 26 files, all byte-identical to the repository copy.
- Training (job 177944 log): 998 episodes in 56 scenes, quota S:F:L:R = 1:9:3:3, wall-recovery shards mixed at 0.18 (1,202 frames, about 22 draws each), 5,701 soft-STOP frames (about 1.8 draws each), validation on all 4,840 `train_cal_dev` frames every 250 steps.

### E0b. Line-by-line: how one model input is built (training vs closed-loop evaluator)
Code: `nav_dataset.py` (render 255-416, `__getitem__` 549-600, collate 650-672), `train_nav_vla.py` (val set 1398-1415, `run_open_loop_validation` 1009-1109, batch 4 at 1985), `nav_policy.py` (`forward` 933-1125, `act_step_cached` 1128-1224, bundle save/load 1227-1340), `nav_policy_worker.py` (301-330), `eval_nav_closed_loop.py` (959-1053), navrun `Config`/`Environment` (copy `diag_n0_stop_work/navrun_config_sim.txt`).

| component | training (shards + `R2RCETrajectoryDataset`) | closed-loop evaluator | same? |
|---|---|---|---|
| renderer | Habitat 0.2.4 GPU EGL (Trinity) | Habitat 0.2.4 Mesa llvmpipe (CPU) | different, no effect (path D) |
| render size | `rgb_px=512` | `rgb_px=image_size=256` | **different** |
| frame post-processing | PIL bilinear (antialiased) 512->256, JPEG q90, decoded at read | none (raw 256 array via /dev/shm) | **different** |
| camera | hfov 90, height 1.25 m (explicit) | hfov 90, height 1.25 m (navrun default) | same |
| actions | forward 0.25 m, turn 15 deg, sliding | same navrun Environment | same (replay position error 0.0000 m, 84/84) |
| history | `select_causal_history_indices(t, 8, hybrid_4g4r)`, valid slots first | same function and layout (`act_step_cached`) | same |
| ViT input | uint8 -> `patchify_qwen35_frames` (/255, mean/std 0.5, 256 px), batched | same, one frame at a time, embeddings cached | same (path B) |
| instruction | `"Navigate: {ins}\nAction:"`, 96 tokens, right-padded in a batch of 4 | same template and text (84/84 equal), batch 1 | same (padding has no effect, path B) |
| proprio | computed, then zeroed (`proprio_mode=none`) | computed, then zeroed | same (zeros) |
| previous action | dropped | dropped | same |
| precision | FSDP2 bf16 autocast | bf16 params + autocast | same to within stop logit 0.008 (p90) |
| STOP read-out | validation ranks `sigmoid(stop_logit)` | `decide_stop(p >= 0.5)` else move argmax; trace tau = inf | trace-and-cut exact (H-e) |

### E1. Closed-loop trace of step 750, native frames (job 178335; files only)
Scripts `stage/debug_nav_v4/analyze_trace_v1.py`, `analyze_progress_v2.py`, outputs `logs/debug_nav_v4/analyze_trace_v1_out.txt`, `analyze_progress_v2_out.txt`, `stuck_analysis_step750.txt`. The trace has step, p_stop, predicted remaining distance, geodesic goal distance and path length (no positions).

| true goal distance | steps (episodes) | median p_stop | share p_stop >= 0.5 | median predicted remaining (m) |
|---|---|---|---|---|
| 0-1 m | 254 (21) | 0.052 | 1.6% | 4.80 |
| 1-2 m | 388 (25) | 0.050 | 1.5% | 4.94 |
| 2-3 m | 689 (35) | 0.050 | 1.3% | 5.17 |
| 3-5 m | 1,890 (50) | 0.050 | 1.8% | 5.13 |
| > 5 m | 13,579 (84) | 0.049 | 1.2% | 6.05 |

- Closed-loop AUROC of p_stop for "within 1 m" 0.589 and "within 3 m" 0.545 (ground-truth frames 0.901).
- Predicted remaining distance vs true distance: Spearman 0.048 (R^2 0.000); vs path walked: -0.596 (R^2 0.303); it falls in 65% of 5-step windows where the agent moves away from the goal (median -0.38 m), as much as when it approaches (-0.41 m).
- p_stop >= 0.5 is 0.0-0.1% of steps at walked/ground-truth-length ratios below 1.25 and 3.8% at 1.5-2.0, also more than 5 m from the goal. The 28 stops come at a median ratio of 1.75, 10.5 m from the goal.
- At each episode's closest approach (21 reach < 1 m), median p_stop is 0.053 and the agent is moving forward; p_stop's upper tail rises only 8-20 steps after the pass.
- 49/84 never come within 3 m: 48 of them enter a 10+ step no-progress run (first at median step 34), the median share of their last 100 steps without progress is 1.00, and 125 of 178 forward actions are blocked. The 35 that reach 3 m have a median of 1 blocked forward and walk 35 m.

### E1b. Training-side labels (`stage/debug_nav_v4/train10pct_summary.*`, positions/actions of 1,082 shard episodes streamed at 8 MB/s; no frames kept)
- Soft-STOP positives: 9.7-9.8% of frames, 3-13 per episode, all in the last ~10% of a trajectory (10th percentile at 0.895 of the way).
- What the model saw as history at those frames (`logs/debug_nav_v4/history_at_stop_frames.txt`): positives sit at step 51 (median; never before step 19) and always have a full 8-frame history. Their 4 global anchors span a median 7.5 m of walking (10th percentile 4.5 m), against 3.0 m for other frames. 13% of other frames come from the first 7 steps, where history slots are still empty. The history itself encodes "about a demonstration's worth has been walked".
- On the 998 training episodes, distance walked alone ranks STOP-positive frames with AUROC 0.827 and step index alone 0.826. On the exact 4,840 validation frames: **distance walked alone 0.860 terminal / 0.867 within 1 m; step index 0.847 / 0.857** (`logs/debug_nav_v4/progress_baseline_caldev.txt`). The model: 0.885 / 0.901 (step 750), 0.901 / 0.921 (step 1250).
- Validation history: terminal AUROC 0.882 (250), 0.885 (750), 0.893 (1000), 0.901 (1250), 0.899 (1500), 0.899 (1750), 0.890 (2000), 0.897 (2250), 0.872 (2500); best composite at step 1250.

### E2. Ground-truth replay through each input path (job 178411, step 750; `logs/debug_nav_v4/results/dbgnav4_r1_step750/analyze_replay_full.txt`)
Inside the unchanged eval launcher, the staged evaluator replays the 84 ground-truth action sequences instead of policy actions. Integrity: positions match the shards to 0.0000 m in 84/84, instructions equal in 84/84, merge passed.

| input path (ground-truth trajectories) | terminal AUROC | near-1 m AUROC | rem MAE (m) | move acc | median terminal p_stop | stop-only SR at p >= 0.5 |
|---|---|---|---|---|---|---|
| A training validation code, shard frames (84 eps) | 0.885 | 0.900 | 2.05 | 0.747 | 0.111 | 21/84 |
| C evaluator as run: native 256 px frames (84 eps) | **0.788** | **0.794** | **2.52** | **0.703** | **0.057** | **9/84** |
| B shard frames through the evaluator's worker (17 eps) | 0.904 | 0.920 | 1.69 | 0.792 | 0.099 | 5/17 |
| D Habitat 512 px + training resize/JPEG (17 eps) | 0.902 | 0.923 | 1.68 | 0.789 | 0.099 | 5/17 |
| A on the same 17 episodes | 0.905 | 0.922 | 1.69 | 0.791 | 0.099 | 5/17 |

- A reproduces the trainer's logged step-750 validation (0.885 / 0.901 / 2.04 / 0.748).
- Frame by frame vs A: B stop-logit difference median 0.000 (p90 0.008), move agreement 0.999; D 0.000 (p90 0.016), 0.996; **C 0.094 (p90 0.547, mean -0.22), remaining distance 1.40 m, move agreement 0.829, move log-prob difference median 0.90 nats**. Pixels vs training frames: C PSNR 29.9 dB, D 44.9 dB.
- Figure `logs/debug_nav_v4/frames_shard_native_D_example.png` (episode 3598, step 0; left training frame, middle native 256 px, right 512 px + training resize/JPEG). Geometry is identical; the native render is crisper and aliased (mean gradient magnitude 6.05 vs 5.60 for the training frame and 5.58 for the corrected frame). The model is sensitive to this texture-level difference.
- Stop-only SR: the agent walks the ground-truth path and STOPs at the first frame with p_stop >= tau (end frames are 0.39 m from the goal). At tau 0.1: A 48/84, C 23/84. Even with perfect navigation and training-matched frames, step 750 at its shipped rule stops on only 21/84 ground-truth paths (62 never cross 0.5).

### E3. What the heads read (job 178411 path A ablations; 1,049 frames: all 463 within 1 m plus every 8th other frame; no padding)
| input variant | terminal AUROC | near-1 m AUROC | rem MAE (m) | Spearman(pred, true rem) | move acc | median terminal p_stop |
|---|---|---|---|---|---|---|
| unchanged | 0.769 | 0.905 | 2.04 | 0.767 | 0.707 | 0.110 |
| instruction of another trajectory | 0.722 | 0.851 | 2.42 | 0.668 | 0.713 | 0.078 |
| global anchors removed (last 4 frames) | 0.624 | 0.616 | 5.40 | 0.262 | 0.708 | 0.049 |
| current frame only | 0.592 | 0.599 | 5.62 | 0.243 | 0.399 | 0.045 |

STOP and remaining distance come from the long-range history. Without it, the current view and three previous frames give 0.62, while move accuracy is unchanged, so the shorter input is not what breaks the heads. The instruction shifts terminal stop logits by a median 0.27 and leaves 96.5% of move decisions unchanged.

### E4. Closed loop with corrected frames (X1, step 750; jobs 178413 + 178421, positions 0-55; `logs/debug_nav_v4/results/x750_trainpipe_t12/compare_vs_178335.txt`)
Paired with 178335 (native frames) on the same 56 episodes:

| | native 256 px (178335) | corrected (training pipeline) |
|---|---|---|
| SR at p_stop >= 0.5 | 1/56 (16 stops) | 2/56 (32 stops) |
| oracle success (3 m); closest approach < 1 m | 23/56; 13 | 18/56; 11 |
| closed-loop AUROC p_stop, d < 1 m / < 3 m | 0.543 / 0.513 | 0.654 / 0.621 |
| AUROC -pred rem, d < 1 m | 0.621 | 0.697 |
| share p_stop >= 0.5 inside / outside 3 m | 1.0% / 1.1% | 12.8% / 6.7% |
| Spearman(pred rem, true d) / (pred rem, path walked) | -0.011 / -0.573 | -0.005 / -0.690 |
| blocked forwards per episode (median); episodes with > 20 | 72; 33 | 112; 50 |
| best in-sample threshold SR (p_stop; rem) | 7/56; 5/56 | 5/56; 6/56 |

Correcting the frames raises stop separation, but reaching falls (more collision loops), so success stays at the floor.

- With training-matched frames the 32 stops (p_stop >= 0.5) come at a median 1.17 of the ground-truth path length walked (IQR 0.74-1.59), a median 9.2 m from the goal. The walked distance at the stop (median 11.7 m; typical ground-truth length 10.2 m) does not follow each episode's own ground-truth length (Spearman -0.29) or its instruction length (0.07). More than 5 m from the goal, p_stop >= 0.5 rises from 0.1% of steps (walked/ground-truth length < 0.25) to 11.6% (1.0-1.25) and stays at 10-14% beyond, about as often as within 3 m of the goal at the same ratio. Predicted remaining distance has R^2 0.37 against (ground-truth length - walked) and 0.001 against true distance. Actions F/L/R 0.899 / 0.024 / 0.078; blocked share of forwards 0.610 (native 0.42 over all 84).

First third alone (positions 0-27):

| | native 256 px (178335) | corrected (training pipeline) |
|---|---|---|
| SR at p_stop >= 0.5 | 1/28 (6 stops) | 2/28 (16 stops) |
| oracle success (3 m) | 11/28 | 9/28 |
| closed-loop AUROC p_stop, d < 1 m / < 3 m | 0.506 / 0.498 | 0.694 / 0.628 |
| share p_stop >= 0.5 inside / outside 3 m | 1.1% / 0.9% | 14.8% / 6.8% |
| Spearman(pred rem, true d) / (pred rem, path walked) | 0.059 / -0.575 | -0.011 / -0.697 |
| actions F / L / R | 0.814 / 0.078 / 0.108 | 0.901 / 0.024 / 0.075 |
| blocked share of forwards; episodes with > 20 blocked | 0.475; 18 | 0.607; 26 |

- With training-matched frames, the 16 stops come at a median 0.96 of the ground-truth path length walked (IQR 0.65-1.60), a median 13.0 m from the goal. The walked distance at the stop (median 9.8 m) sits at the typical demonstration length and does not follow each episode's own ground-truth length (Spearman -0.59) or its instruction length (0.10). More than 5 m from the goal, p_stop >= 0.5 rises from 0.0% (ratio < 0.25) to 21.7% (ratio 1.25-1.5). Predicted remaining distance has R^2 0.36 against (ground-truth length - walked) and 0.000 against true distance.
- The corrected trajectories leave the native ones at a median step 11. Reaching does not improve.

### E4b. Final best bundle (X2 = step 1250, `best_bundle/` weights; corrected frames; job 178424, positions 0-27; `logs/debug_nav_v4/results/x1250_trainpipe_t1/`)
Paired with step 750 under the same corrected evaluator on the same 28 episodes (`compare_vs_x750_t1.txt`):

| | step 750 (X1) | step 1250 final best (X2) |
|---|---|---|
| SR at p_stop >= 0.5 (paired: both / only 750 / only 1250) | 2/28 | **6/28** (2 / 0 / 4) |
| STOPs issued | 16 | 25 |
| oracle success (3 m); closest < 1 m | 9/28; 6 | 12/28; 8 |
| closed-loop AUROC p_stop, d < 1 m / < 3 m | 0.694 / 0.628 | **0.584 / 0.536** |
| share p_stop >= 0.5 inside / outside 3 m | 14.8% / 6.8% | 19.3% / 22.0% |
| Spearman(pred rem, true d) / (pred rem, path walked) | -0.011 / -0.697 | -0.116 / -0.572 |
| blocked forwards per episode (median); episodes with > 20 | 92; 26 | 78; 20 |
| STOP position | 0.96 x ground-truth length walked, 13.0 m from goal (n=16) | 1.22 x (IQR 0.98-1.69), 7.1 m from goal (n=25) |

**A model-free rule explains the gain** (`logs/debug_nav_v4/results/progress_rule_sr.txt`, `stage/debug_nav_v4/progress_rule_sr.py`). "STOP at the first step with 8.76 m walked" uses no image and no instruction; 8.76 m is the median path length of the 998 training episodes, not tuned on these scenes. On the same trajectories it gets:

| trajectories | model's own rule (p_stop >= 0.5) | walk 8.76 m, then STOP |
|---|---|---|
| step 750, native frames (178335, 84 eps) | 1/84 | 19/84 |
| step 750, corrected frames (X1, 56 eps) | 2/56 | 8/56 |
| step 1250 final best, corrected frames (X2, 28 eps) | 6/28 | 6/28 |

More training moved the final bundle's STOP to where an odometer would put it, not to the goal. **H-d is rejected as an explanation**: by the pre-stated rule the final bundle needs closed-loop AUROC >= 0.75, and it has 0.584. Its success rises from 2/28 to 6/28 on paired episodes, partly from better reaching (oracle 12/28 vs 9/28) and partly from a better-calibrated progress-timed STOP that matches a no-model rule exactly.

### E5. Can a re-fit STOP head read the goal from h? (leave-one-scene-out probes; `stage/debug_nav_v4/probe_hidden.py`)
Pre-stated: viable if the probe reaches AUROC >= 0.80 within 2 m on held-out scenes and beats the model's own head by >= 5 episodes in exact SR; not viable if AUROC <= 0.70.
- X1 positions 0-27 (5,600 states): probe AUROC within 1 m 0.60-0.72, within 2 m 0.69-0.73 for lambda 1-1000 (model's own head 0.775 within 1 m, progress alone 0.68); h predicts path walked (rho 0.61-0.63) better than goal distance (0.30-0.43); exact SR with held-out thresholds: probe 1-3/28, own head 0/28, ceiling 9/28. Below the viability bar on these 28 episodes.
- **X1 positions 0-55 (11,200 states, 56 episodes; `logs/debug_nav_v4/results/x750_trainpipe_t12/probe_out.txt`)**, lambda 10: probe AUROC on the held-out scene within 1 / 2 / 3 m is 0.759 / 0.769 / 0.760 (mean of 5 folds; folds range 0.49-0.99). The model's own p_stop gets 0.692 within 1 m, progress alone 0.575. h predicts log distance walked (rho 0.70) far better than log goal distance (0.23). Exact closed-loop SR with thresholds chosen on the other 4 scenes: probe rule 5/56, the model's own p_stop 6/56, ceiling (ever within 3 m) 18/56.
- **Verdict: not viable.** The probe stays below 0.80 within 2 m and does not beat the own head, so re-fitting only the STOP head on the policy's own states would not lift success. The representation h mostly encodes distance walked; the fix has to train the backbone on the policy's own states.

## Rejected explanations
- **Model-input construction (H-a):** history selection, frame mask, instruction text and template, proprio (zeros in both), previous action (dropped in both), batching/padding, cached per-frame ViT embeddings, bf16 numerics: the evaluator's worker reproduces the training validation outputs on the same frames (stop-logit difference median 0.000).
- **Camera, action semantics, renderer:** identical settings; ground-truth replays land on the shard poses to 0.0000 m; Mesa vs GPU EGL makes no difference once frames go through the training resize/JPEG (path D).
- **Stop region too small (H-c):** p_stop is flat even within 1 m and at the closest approach.
- **Read-out artefact (H-e):** the suppressed trace equals the real rule up to the first crossing.
- **Threshold miscalibration as the main problem:** at the best in-sample threshold the native trace reaches 10/84, but only through early stops near a 3 m radius; p_stop does not rank positions (closed-loop AUROC 0.59). Recalibration cannot fix the ranking.

## Proposed fix, decisive short experiment, pass criterion
**1. Fix the evaluator (bug; mandatory; cheap).** Render at 512 px and pass each frame through `nav_dataset.encode_rgb_jpeg(256, q90)` and `decode_rgb_jpeg`, the training read path. Implemented and unit-tested in the staged copy (`stage/debug_nav_v4/code_dbg3/`, `debug_replay_gt.TrainPipelineEnv`, enabled by `NAV_DEBUG_TRAIN_PIPELINE=1`; diff `stage/debug_nav_v4/dbgreplay3_eval_nav_closed_loop.diff`). The official tar should make it the default. Cost: about 0.30 s per step instead of 0.18 s (Mesa at 512 px), so evaluation takes about 1.7x longer. Every closed-loop number so far (v3 N0/N1 val_unseen, v4 step 750) used the mismatched frames.

**2. Change what STOP and remaining distance are trained on (recipe).** The heads learned distance walked because no training state separates it from distance to the goal. Train them, and the move head, on states where the two disagree:
- roll out the current policy (corrected evaluator, STOP suppressed) in the 56 training scenes;
- label each visited state with geodesic distance to the goal (navmesh): STOP target d <= 1.0 m, remaining-distance target = geodesic distance, not remaining demonstration path;
- label moves with the shortest-path follower's action (`navrun.sim.Environment.follower`), which also supplies the wall-recovery actions that 1,202 recovery frames did not;
- mix these states with the demonstrations (DAgger-style aggregation).
The trainer needs one change: a shard type with per-frame STOP and remaining-distance targets (recovery shards currently disable both).

**3. Smallest experiment that shows it works closed loop before a full run.**
- Package the 56 training scenes for Orchard (CPU; about 5 GB from trinity-2-28 to GCS, about 11 min at 8 MB/s).
- Collect: 150 training episodes x <= 150 steps with step 1250, corrected evaluator, frames through the training pipeline, poses, geodesic distances, follower actions: about 1.9 GPU-h (three 45-min 1-GPU preempt jobs).
- Fine-tune: from the final best bundle (step 1250), 300 steps on 4 GPUs, each batch half demonstrations and half collected states: about 3.1 GPU-h.
- Evaluate: the 84-episode `train_cal_dev` trace with the corrected evaluator: about 1.3 GPU-h (three 1-GPU jobs).
- Total about 6.3 GPU-h and 3 h wall, against the 14 GPU-h on hold.

**Pass criterion (fixed now, on `train_cal_dev`, corrected evaluator, versus step 1250 under the same evaluator):** SR at the bundle's own rule (p_stop >= 0.5) >= 10/84; closed-loop AUROC(p_stop, goal < 1 m) >= 0.80; Spearman(predicted remaining distance, true goal distance) >= 0.5 (now about 0); median goal distance at STOP < 3 m (now 9.2 m for step 750 and 7.1 m for step 1250); blocked share of forward actions <= 25% (now 61%); and SR beats the model-free "walk 8.76 m, then STOP" rule on the same trajectories by >= 5 episodes (the final bundle now ties it, 6/28 vs 6/28). **Fail:** SR <= 5/84 or AUROC < 0.70. Then this recipe does not reach non-trivial success at 10% data scale, and the next lever is more data (`train_full`, 10,819 episodes, not rendered).

## What the navigation claim can and cannot be with the runs in hand
- **Cannot:** any closed-loop comparison of N0, N1 and the new model. Every closed-loop number so far was measured with mismatched frames. With corrected frames, v4 still succeeds on 2/56 at step 750, and the final bundle's 6/28 equals what a no-model walked-distance rule gets on the same trajectories. Three arms near 1% success compare nothing. The open-loop stop AUROC cannot carry the claim either: on the same frames, a progress-only rule with no image reaches 0.86.
- **Every closed-loop success number needs the no-model control.** Report next to it the SR of "walk the median training path length (8.76 m), then STOP" on the same trajectories; this needs no extra GPU time. At present that control beats or ties the learned STOP everywhere (19/84 vs 1/84; 8/56 vs 2/56; 6/28 vs 6/28).
- **Can:** the diagnosis itself; and, after the fix, a pre-registered comparison on `train_cal_dev` followed by val_unseen, both with the corrected evaluator for every arm.
- `N1_v4` (held) and the new model under the unchanged v4 recipe would inherit the same shortcut; their GPU-hours are better spent after the experiment above passes.

## Jobs run
All 1-GPU `preempt` (`-A mt01 -q preempt_qos -c 16 --mem=128G`, <= 45 min, <= 2 queued or running), through the sha-pinned `spatial_v2/orchard_submit_gcs.sh` and the unchanged eval launcher. Every job had a self-checking dry run (first stdout line `DRY RUN (not submitted):`, no new job in `squeue`; `logs/debug_nav_v4/<job>/dry_check.txt` or the dry run output beside it) and was followed by one read-only watchdog: `logs/debug_nav_v4/watchdog_multi.sh`, status `logs/debug_nav_v4/watch_status.txt`, one `ssh orchard` per minute for all jobs.
- Code tars (staged copies of the verified v4 tree, new GCS names under `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/debug_nav_v4/code/`; diffs kept in `stage/debug_nav_v4/`):
  - `nav_e2e_code_v4_dbgreplay1.tar.zst` (sha256 b2bb0c1b...d1b4): teacher-forced replay (paths A-D).
  - `dbgreplay2` (489cf751...c7ef): adds the episode slice and the h dump.
  - `dbgreplay3` (020ddf14...931b): adds the corrected-frame option.
  All additions are inert unless their `NAV_DEBUG_*` variable is set, and refused outside `train_cal_dev` trace mode. Local tests passed before submission.
- 178410 `dbgnav4_r1smoke_step750`: replay smoke, 2 episodes, COMPLETED 0:0 in 7:32.
- 178411 `dbgnav4_r1_step750`: replay R1, 84 episodes, COMPLETED 0:0 in 37:51.
- 178413 `dbgnav4_x750_trainpipe_t1`: X1, step 750, corrected frames, positions 0-27, COMPLETED 0:0 in 23:12.
- 178421 `dbgnav4_x750_trainpipe_t2`: X1 positions 28-55, COMPLETED 0:0 in 21:05.
- 178422 `dbgnav4_x750_trainpipe_t3`: X1 positions 56-83, cancelled by me while pending (never started) to give its slot to the final-bundle test after the orchestrator's 08:15 notice. A two-job submission loop at 07:57 was refused by the session's permission classifier (nothing submitted); each job was then submitted on its own.
- 178424 `diag_N0_v4_step1250_trainpipe_caldev_trace_t1`: X2, final best bundle (`best_bundle/BEST_BUNDLE_READY.json` READY, step 1250, weights sha256 7bf83fe6...f0cb, identical to `best_snapshots/step_1250_5b316adea2d1`, used here), corrected frames, positions 0-27; output `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/eval/diag_N0_v4_final_caldev_trace/`; COMPLETED 0:0 in 21:10.
- 178446 `diag_N0_v4_step1250_trainpipe_caldev_trace_t2`: X2 positions 28-55, submitted 09:00 ET and cancelled by me at 09:43 ET while still pending (never started): Slurm's start estimate had slipped from 09:39 to 11:55 ET behind higher-priority 8-GPU jobs. To finish the final-bundle trace later, the dry-run-checked scripts are `logs/debug_nav_v4/dbgnav4_x1250t2/` and `dbgnav4_x1250t3/` (positions 28-55, 56-83). Analyze with `bash stage/debug_nav_v4/fetch_and_analyze_traces.sh <label> <run ids>`, then `compare_traces.py` against `logs/debug_nav_v4/results/x750_trainpipe_t12/episodes_union.jsonl`.
- No jobs of this lane remain queued or running.
- Outputs: `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/debug_nav_v4/{eval,replay,hidden}/<run>/`; local copies under `logs/debug_nav_v4/results/`.

## Uncertain
- How much each cause contributes on its own: corrected frames change trajectories from about step 11, so the effects interact.
- Whether a head trained on the policy's own states could still work with a better probe or more states: the linear probe on 56 episodes stays below the bar (0.77 within 2 m; exact SR 5/56 vs 6/56), but folds vary from 0.49 to 0.99 across scenes.
- Whether 300 fine-tune steps on on-policy states at 10% data scale suffice; the pass criterion is fixed in advance.
- Instruction-blindness is measured on ground-truth frames; its closed-loop cost is not separated.
- The final best bundle was traced on 28 episodes only (positions 0-27); its 6/28 vs 2/28 and its tie with the no-model rule are paired but small-sample.
- One seed; 84 calibration episodes or fewer per arm; `train_cal_dev` scenes are training-distribution scenes, likely easier than val_unseen (not touched).
