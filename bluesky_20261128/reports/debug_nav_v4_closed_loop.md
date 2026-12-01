# Debug: N0_v4 closed-loop failure (lane `spatial_v2_v11/debug_nav_v4_closed_loop`, trinity-2-18)

Started 2026-12-01 06:45 ET. Status: IN PROGRESS (this file is written as the work goes; sections marked PENDING are not done).

## Question
`N0_v4` step 750 separates stop from non-stop on held-out `train_cal_dev` frames from ground-truth trajectories (stop AUROC about 0.9), yet on 84 closed-loop episodes from the same five scenes it succeeds once (1/84) and its stop probability is the same inside and outside the 3 m radius (median 0.050 both). Why, and what is the smallest experiment that would show a fix works closed-loop?

## Hypotheses and refuting observations (written 06:45 ET, before any test)
| id | hypothesis | observation that REFUTES it | cheapest test |
|---|---|---|---|
| H-a | Harness mismatch: the closed-loop evaluator builds model inputs (frames, history order/count, mask, image size/preprocessing, instruction text, proprioception, early-step history, action-label order) differently from the training dataset. | Line-by-line comparison finds no difference that reaches the model, AND a teacher-forced replay of ground-truth trajectories through the evaluator's input path gives the same stop logit, move logits and remaining distance as the training-side code for the same frames (abs logit difference < 0.05 on rendered-vs-stored frames once rendering differences are separated). | Code comparison (files); then a 1-GPU replay job. |
| H-a2 | Simulator mismatch: Habitat in the evaluator (camera height, HFOV, resolution, step size, turn angle, renderer) differs from how the training frames were produced. | Training frames were rendered with the same sensor and action settings, and a Habitat re-render of a ground-truth pose matches the stored training frame. | Config comparison (files); pixel comparison in the replay job. |
| H-b | Inputs are built correctly, but the policy's own rollouts leave the demonstration distribution (off-path views, its own turning histories), so the stop head has nothing to go on. | Replay of ground-truth trajectories through the evaluator path ALSO fails to separate stop (then the shift is not caused by rollouts); or closed-loop steps that stay on/near the ground-truth path separate no better than off-path steps. | Replay job; trace split by on/off path if positions exist. |
| H-c | Stop target is defined on remaining ground-truth path length <= 1.0 m, so the head fires only in a small region the policy rarely reaches; "inside 3 m" is the wrong place to look. | Closed-loop steps within 1 m of the goal (21 episodes reach it) show the same stop probability as steps over 5 m away. | Trace binning (files). |
| H-d | The snapshot is early (step 750 of 2,500). | Validation metrics are already on their plateau at step 750 AND the final bundle's closed-loop trace looks the same (no separation, success <= 3/84). | Validation history (files); final-bundle trace job. |
| H-e | The trace-and-cut read-out (stop suppressed, success computed by cutting at the first step with p_stop >= 0.5) differs from true closed-loop stopping. | Code shows the suppressed run takes the same actions and builds the same inputs as the real rule up to the first qualifying step. | Code reading (files). |
| H-f | Progress shortcut: on demonstration paths, remaining distance and "stop now" are fully predictable from elapsed progress (history length, steps or distance travelled, instruction length), so the heads learned progress, not place; open-loop validation on ground-truth paths cannot tell the two apart. | In closed-loop traces, predicted remaining distance follows true distance to goal at least as well as it follows elapsed steps or distance travelled (partial correlation), and p_stop does not rise with elapsed progress far from the goal. | Regression on the per-step trace (files). |

More than one may hold. Results go below; nothing above is edited after testing.

## Evidence log

### E0. Settings actually loaded (files; 06:50 ET)
- Step-750 bundle `nav_policy_config.json` (copied to `stage/debug_nav_v4/step750_cfg/`): history_frames 8, history_mode hybrid_4g4r, proprio_mode **none**, drop_prev_action true, factorized STOP head, subgoal_cond_move true, stop_uses_polar_cond false, rem-dist head on, stop_radius_m 1.0, label smoothing 0.05, image_size 256, max_text_tokens 96. These match the v4 launcher defaults (`orchard_train_nav_vla.sh:59-90`). `best_val.json`: 4,840 val frames, 84 terminal, 463 within 1 m; terminal AUROC 0.885, near-1 m AUROC 0.901, rem MAE 2.04 m, move acc 0.748; median p_stop 0.110 terminal vs 0.050 non-terminal.
- Trace run worker meta: bf16 params, Mesa llvmpipe rendering (`habitat_gpu_mode=mesa`), 256 px, hfov 90, stop suppressed, prob rule.

### E0b. Line-by-line: how one model input is built (training dataset vs closed-loop evaluator)
Code: `nav_dataset.py` (render 255-416, `__getitem__` 549-600, collate 650-672), `train_nav_vla.py` (val set 1398-1415, `run_open_loop_validation` 1009-1109, call with `--batch-size` 4 at 1985), `nav_policy.py` (`forward` 933-1125, `act_step_cached` 1128-1224, bundle save/load 1227-1340), `nav_policy_worker.py` (IPC step 301-330), `eval_nav_closed_loop.py` (loop 959-1053), navrun `Config`/`Environment` (copy in `diag_n0_stop_work/navrun_config_sim.txt`).

| component | training (shards + `R2RCETrajectoryDataset`) | closed-loop evaluator | same? |
|---|---|---|---|
| renderer | Habitat 0.2.4 GPU EGL (Trinity) | Habitat 0.2.4 Mesa llvmpipe (CPU) | different, no effect (path D) |
| render size | `rgb_px=512` | `rgb_px=image_size=256` | **different** |
| frame post-processing | PIL bilinear (antialiased) 512->256, JPEG q90, decoded at read | none (raw 256 array via /dev/shm) | **different** |
| camera | hfov 90, height 1.25 m (explicit) | hfov 90, height 1.25 m (navrun default) | same |
| actions | forward 0.25 m, turn 15 deg, sliding (navrun) | same navrun Environment | same |
| history | `select_causal_history_indices(t, 8, hybrid_4g4r)`, valid slots first, mask after | same function, same layout (`act_step_cached`) | same |
| ViT input | uint8 frames -> `patchify_qwen35_frames` (/255, mean 0.5 std 0.5, 256 px) in a batch | same, one frame at a time, embeddings cached | same (numerically identical, path B) |
| instruction | `"Navigate: {ins}\nAction:"`, max 96 tokens; right-padded within a 4-sample batch (validation batches are mostly one episode, so little padding) | same template, batch 1, no padding | same text (`instr_equal` checks); padding differs, no effect (path B) |
| proprio | 8-d computed then zeroed (`proprio_mode=none`) | computed by evaluator then zeroed | same (zeros) |
| previous action | dropped (`drop_prev_action`) | dropped | same |
| precision | FSDP2 bf16 autocast (validation) | bf16 params + autocast | same to within logit 0.016 (p90, path B) |
| STOP decision | validation: `sigmoid(stop_logit)` ranking | `decide_stop(p >= 0.5)`, else move argmax; trace: tau=inf | n/a |
| trace-and-cut (H-e) | n/a | suppressed run takes the move argmax at every step; the real rule takes the same action until its first p >= 0.5 step, and inputs never depend on STOP | identical up to the cut: H-e refuted by code |

### E1. Trace analysis plan (written before running it)
Predictions: H-c predicts p_stop elevated in the 0-1 m bin relative to >5 m; refuted if the 0-1 m median equals the >5 m median. H-f predicts pred_rem_dist tracks path length travelled (or step) better than true distance; refuted if the partial correlation with true distance dominates. H-b predicts that on-path-like steps (efficient progress so far) separate better than off-path steps; the trace has no positions, so "on path" is approximated by progress efficiency (d0 - d_t)/path_len_t.

### E1 results (files only; scripts `stage/debug_nav_v4/analyze_trace_v1.py`, `analyze_progress_v2.py`; outputs `logs/debug_nav_v4/analyze_trace_v1_out.txt`, `analyze_progress_v2_out.txt`)
The trace carries step, p_stop, predicted remaining distance, geodesic distance to goal and path length; no positions or per-step actions (forward moves are inferred from path-length increments).

| true goal distance | steps (episodes) | median p_stop | share p_stop >= 0.5 | median predicted remaining (m) |
|---|---|---|---|---|
| 0-1 m | 254 (21) | 0.052 | 1.6% | 4.80 |
| 1-2 m | 388 (25) | 0.050 | 1.5% | 4.94 |
| 2-3 m | 689 (35) | 0.050 | 1.3% | 5.17 |
| 3-5 m | 1,890 (50) | 0.050 | 1.8% | 5.13 |
| > 5 m | 13,579 (84) | 0.049 | 1.2% | 6.05 |

- Closed-loop AUROC of p_stop for "within 1 m" is 0.589 (validation on ground-truth frames: 0.901); for "within 3 m" 0.545. Predicted remaining distance does slightly better (AUROC 0.666 at 1 m) but is far from usable: median 4.8 m when the agent is within 1 m.
- **Remaining-distance head follows distance walked, not distance to goal.** Spearman(pred_rem, true distance) = 0.048; Spearman(pred_rem, path length) = -0.596; R^2 0.000 vs 0.303. Within episodes the head tracks path length more than distance in 51 of 78 episodes. Over 5-step windows in which the agent moves AWAY from the goal (path +0.75 m, distance +0.5 m), the predicted remaining distance still falls (median -0.38 m, falling in 65% of windows), exactly as when it moves toward the goal (median -0.41 m, 65%).
- **p_stop rises with walking, not with arrival.** Binned by path walked over ground-truth path length (L_t/L_gt): share p_stop >= 0.5 is 0.0-0.1% for ratios below 1.25, 3.8% at 1.5-2.0 and 2.2% above 2; the same holds for steps more than 5 m from the goal (4.2% at 1.5-2.0). The 28 stops under tau 0.5 happen at a median ratio of 1.75 (IQR 1.57-2.95), median 10.5 m from the goal.
- Aligned on each episode's closest approach (21 episodes reach < 1 m): median p_stop is 0.053 at the closest point (median 0.32 m away) and the agent is moving forward (share 1.00); the upper tail of p_stop rises only 8-20 steps AFTER the pass (p90 0.32 at +8, 0.67 at +20). Agents walk through the goal region; 19 of 35 episodes that enter 3 m enter it more than once.
- On-path-like steps (efficient progress so far, 1,204 steps) separate better (AUROC 0.77 at 1 m) than off-path steps (0.57), but on such steps distance walked and distance to goal coincide, so this does not tell place recognition from progress (only 7 episodes contribute in-radius on-path steps).
- **Reaching fails separately from stopping: absorbing collision loops.** 49/84 episodes never come within 3 m. 48 of those 49 enter a no-progress run of 10+ steps (first at median step 34); the longest run has a median of 116 steps; the median share of the last 100 steps without progress is 1.00 (permanently stuck); 125 of 178 forward actions per episode are blocked (median). The 35 episodes that do enter 3 m have a median of 1 blocked forward and walk 35 m, through the goal region. Overall 42.0% of forward actions are blocked; demonstrations contain none. Output `logs/debug_nav_v4/stuck_analysis_step750.txt`.
- Training side (`stage/debug_nav_v4/train10pct_summary.*`, 1,082 shard episodes streamed from `r2rce_train_10pct_s0.tar.zst`, no frames kept): 998 training episodes; soft-STOP positives 9.7-9.8% of frames (trainer counts 5,701), 3-13 per episode (median 5), all in the last ~10% of each trajectory (10th percentile at 0.895 of the way). Each was drawn about 1.8 times over 2,500 steps. On demonstrations, **distance walked alone ranks STOP-positive frames with AUROC 0.827 and step index alone 0.826**; R^2 of log remaining distance on distance walked is 0.30. The 0.89-0.90 validation AUROC therefore cannot distinguish goal recognition from progress counting. v4 also mixes the wall-recovery shards (1,202 frames, mix 0.18, so about 22 draws each).
- **On the exact validation frames (84 `train_cal_dev` episodes, 4,840 frames), a progress-only rule with no image and no instruction reaches terminal-STOP AUROC 0.860 and near-1 m AUROC 0.867 (distance walked; step index 0.847 / 0.857).** The model reaches 0.885 / 0.901 at step 750 and 0.901 / 0.921 at step 1250. So the open-loop metric that v4 was selected on is mostly a progress score. Output `logs/debug_nav_v4/progress_baseline_caldev.txt`.
- Validation history (job 177944 log): terminal AUROC 0.882 (step 250), 0.885 (750), 0.901 (1250, current best), 0.890 (2000); near-1 m 0.898-0.923; rem MAE 2.10 to 1.89 m. Open-loop metrics are flat from step 250, so H-d predicts little closed-loop change.

### E2. GPU replay plan (written before running)
Job R1, 1 GPU preempt, step-750 bundle (the bundle traced in 178335). Inside the unchanged eval launcher, a staged evaluator copy replays the 84 `train_cal_dev` ground-truth action sequences instead of policy actions and records per-frame p_stop, move log-probs, predicted remaining distance and positions:
- C: native 256 px Mesa render through the real IPC worker (`act_step_cached`): the evaluator's exact input path on ground-truth trajectories.
- B: the training shard frames (512 px GPU render, PIL to 256, JPEG q90) through the same worker: isolates frames from the cached batch-1 model path.
- D: Mesa 512 px, then the training resize and JPEG, through the worker: isolates the renderer from the resize/JPEG pipeline.
- A: the training validation code path (`R2RCETrajectoryDataset` + `nav_collate_fn` + batched `forward`, batch 4, bf16) on the shard frames, plus three ablations on a frame subset: global history anchors removed, current frame only, instruction swapped with another episode's.
### E3. Plan for the current best snapshot (written 07:20 ET, before running)
Jobs F1/F2: step-1250 best snapshot (`best_snapshots/step_1250_5b316adea2d1`, best validation composite 0.810), same STOP-suppressed trace as 178335, run as two halves of the frozen 84 (manifest positions 0-41 and 42-83) because one worker needs about 52 min. Staged code tar 2 (`nav_e2e_code_v4_dbgreplay2.tar.zst`, sha256 489cf75113a9ba2819bfc42ae0b234706ec685aa9b7e181aa9bcf6f1f77fc7ef, diffs `stage/debug_nav_v4/dbgreplay2_*.diff`) also dumps the STOP head's input h (512-d) at every step; actions are unchanged.
- **H-d criterion.** H-d survives only if step 1250 reaches >= 5/84 at its own rule (p_stop >= 0.5) AND closed-loop AUROC(p_stop, goal distance < 1 m) >= 0.75. It is refuted if SR <= 3/84 and that AUROC is < 0.70.
- **Head-only fix test (F-a), exact on the traced trajectories.** STOP only ends an episode, so any new stop rule's success on these trajectories is exact. Leave-one-scene-out linear probes on h, with thresholds chosen on the other 4 scenes: if the probe reaches AUROC >= 0.80 for "within 2 m" on held-out states and beats the model's own head (also with held-out thresholds) by >= 5 episodes, a STOP/remaining-distance head re-fit on the policy's own states is a viable cheap fix. If probe AUROC <= 0.70, h does not carry goal proximity on the policy's own states, and the fix has to reach the backbone (on-policy fine-tuning).

### E2a. Smoke result (job 178410, 2 episodes, 100 frames; preliminary)
- B vs A (same shard frames; evaluator worker `act_step_cached` batch 1 vs training validation `forward` batch 4): stop-logit difference median 0.000 (p90 0.016), move argmax agreement 1.000, remaining distance identical. **The evaluator's model path reproduces training exactly.**
- D vs A (Habitat-Mesa 512 px + training resize/JPEG vs the GPU-rendered training frames): stop-logit difference median 0.000 (p90 0.016), move agreement 0.99, remaining distance within 0.05 m; pixels PSNR 45.5 dB. **The renderer (Mesa vs GPU EGL) does not matter.**
- C vs A (native 256 px render, the evaluator's actual frames): pixels PSNR 33.0 dB (mean abs diff 2.9 levels); move argmax agreement 0.92, max move log-prob difference median 1.02 nats, remaining distance differs by median 0.77 m, median terminal p_stop 0.066 vs 0.203; terminal AUROC 0.81 vs 0.92, near-1 m 0.88 vs 0.95. **The evaluator's image pipeline is a real train/eval mismatch.**
- Ablations on 21 frames: removing the global history anchors (recent 4 frames only) drops stop AUROC to 0.49 and remaining-distance correlation to 0.32; swapping the instruction leaves the move argmax unchanged on all 21 frames and moves the stop logit by median 0.08.

### E2b. R1 path A and ablations (job 178411, 84 episodes; `logs/debug_nav_v4/results/dbgnav4_r1_step750/analyze_A_only.txt`)
- **Path A reproduces the training run's own step-750 validation**: terminal AUROC 0.885, near-1 m 0.900, remaining-distance MAE 2.05 m, move accuracy 0.747 (logged: 0.885 / 0.901 / 2.04 / 0.748). The replay harness measures the same thing the trainer measured.
- Ablations on 1,049 frames (all 463 within-1 m frames + every 8th other frame; batched within episode, no padding):

| input variant | terminal AUROC | near-1 m AUROC | rem MAE (m) | Spearman(pred rem, true rem) | move acc | median terminal p_stop |
|---|---|---|---|---|---|---|
| unchanged | 0.769 | 0.905 | 2.04 | 0.767 | 0.707 | 0.110 |
| instruction swapped (another trajectory's) | 0.722 | 0.851 | 2.42 | 0.668 | 0.713 | 0.078 |
| global anchors removed (last 4 frames only) | 0.624 | 0.616 | 5.40 | 0.262 | 0.708 | 0.049 |
| current frame only | 0.592 | 0.599 | 5.62 | 0.243 | 0.399 | 0.045 |
| progress-only rule (distance walked, all 4,840 frames) | 0.860 | 0.867 | - | - | - | - |

- STOP and remaining distance come from the long-range history (the global anchors). Without them, the current view plus three previous frames give near-1 m AUROC 0.62, although move accuracy is unchanged, so the shorter input itself is not what breaks the heads. The instruction adds little (0.905 to 0.851). **The move head ignores the instruction**: with another trajectory's instruction it takes the same argmax on 96.5% of frames and its accuracy is unchanged (0.713 vs 0.707).

Predictions for R1. Harness sound (H-a, H-a2 refuted): C's terminal and near-1 m AUROC within about 0.05 of A's (A should reproduce 0.885 / 0.901), and frame-wise |delta stop logit| small (median < 0.3). Harness mismatch: C's AUROC well below A's (< 0.80) with B close to A (frames are the cause) or B far from A (model path is the cause); D separates renderer from resize/JPEG. Progress shortcut (H-f): p_stop and remaining distance barely change when the instruction is swapped (instruction-blind stopping), and removing the global anchors lowers stop AUROC toward the progress-free level.

## Rejected explanations
PENDING

## Cause as far as tests establish it
PENDING

## Proposed fix, decisive short experiment, pass criterion
PENDING

## What the navigation claim can and cannot be with the runs in hand
PENDING

## Jobs run
All 1-GPU `preempt` (`-A mt01 -q preempt_qos -c 16 --mem=128G`), submitted through the sha-pinned `spatial_v2/orchard_submit_gcs.sh` with the unchanged eval launcher; every dry run passed (first stdout line `DRY RUN (not submitted):`, no new job in `squeue`). One read-only watchdog for all jobs: `logs/debug_nav_v4/watchdog_multi.sh` (status `logs/debug_nav_v4/watch_status.txt`, one `ssh orchard` per minute).
- Code: staged copy `stage/debug_nav_v4/code_dbg1/` of the verified v4 tar (all 26 files byte-identical to the repository) plus `debug_replay_gt.py`, `debug_replay_trainpath.py` and a 3-hook change to `eval_nav_closed_loop.py` (diff `stage/debug_nav_v4/dbgreplay1_eval_nav_closed_loop.diff`), active only when `NAV_DEBUG_REPLAY_GT` is set, and only in `train_cal_dev` trace mode. Tar `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/debug_nav_v4/code/nav_e2e_code_v4_dbgreplay1.tar.zst` (sha256 b2bb0c1b198590994366b88b461d55e008bbd2a4be08a303b8f6000f1555d1b4). Local tests before submission: fake-Habitat replay through the evaluator's own fail-closed merge (passes; path D reproduces the shard pipeline bit-for-bit, PSNR 108 dB) and path A on 3 real shard episodes with a stub model.
- 178410 `dbgnav4_r1smoke_step750`: smoke, 2 episodes, 20 min limit, submitted 07:10 ET.
- 178411 `dbgnav4_r1_step750`: full replay R1 (84 episodes), 45 min limit, submitted 07:12 ET. Outputs: `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/debug_nav_v4/eval/<run>/` and `.../debug_nav_v4/replay/<run>/`.
- 178410 result: COMPLETED 0:0 in 7:32; merge passed; replay files uploaded (local copy `logs/debug_nav_v4/results/dbgnav4_r1smoke_step750/`).
- Code tar 3 `nav_e2e_code_v4_dbgreplay3.tar.zst` (sha256 020ddf1473b0526f09da76f19cb7782b671cb08a55795e4663e71c344eb1931b; diffs `stage/debug_nav_v4/dbgreplay3_*.diff`) adds `NAV_DEBUG_TRAIN_PIPELINE=1`: the **corrected evaluator**, which renders at 512 px and passes every frame through `nav_dataset.encode_rgb_jpeg(256, q90)` + `decode_rgb_jpeg` before the worker, exactly as the training shards were written and read (wrapper unit-tested: frames bit-identical to the training pipeline).
- 178413 `dbgnav4_x750_trainpipe_t1`: X1 = corrected-evaluator closed-loop trace of the same step-750 bundle as 178335, manifest positions 0-27 (thirds t2/t3 = 28-55, 56-83 follow), h dumped; 40 min limit, submitted 07:24 ET.

## Uncertain
PENDING
