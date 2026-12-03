# Navigation noise floor: what the eight arms support, a protocol that can resolve arms, and its first experiments

Lane `spatial_v2_v11/nav_noise_floor_replan`, trinity-2-18, 2026-12-03 from 03:06 EST. Relative paths resolve under
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Events: `logs/nav_noise/status.txt`.
- **Data:** every number comes from the 84 held-out training-scene episodes (`train_cal_dev`), the training jobs' own
  records, or GCS object metadata. No unseen-environment file was read.
- **Jobs:** this lane submitted no GPU job. It submitted one CPU-only merge job on `preempt`, which the brief allows.
- **Cross-check:** Codex `gpt-6.2-astra` returned FIX-FIRST. Every finding is fixed or answered in section 8, and this
  report already reflects the fixes.

## Question
X2's recipe with seed 18 (X2b) scored 18 of 84 where seed 17 (X2) scored 30. The lane answers four questions:
- Where do the two seeds differ?
- Which measures hold still across seeds?
- What do the eight one-seed arms actually support?
- Which protocol can tell two recipes apart at a cost the line can pay?

## Answer
- **The seeds differ by route and by stopping, about equally.** Of 26 own-rule flips:
  - 14 are reach flips. Only one seed comes within 3 m; the other's closest approach is a median 7.8 m away, so it
    took a different route, not a near miss.
  - 12 are stop-timing flips on episodes both seeds reach.
  - The two action streams part at step 5 (median).
- **The run-to-run spread of stopping is concentrated in the STOP head on the policy's own path.**
  - X2b's closed-loop AUROC (p_stop vs goal < 1 m) is 0.60 against X2's 0.74, the lowest of all eight arms.
  - On ground-truth frames of the same episodes the two seeds agree (terminal STOP AUROC 0.886 vs 0.890).
  - X2b's best single threshold in hindsight reaches only 20, so recalibration would not close the gap.
  - Across the five X2-family runs, own-rule totals co-vary across episodes (covariance 10.9 of SD² 21.8). Reaching
    on the executed path co-varies little (3.8 of 16.3).
- **What the eight arms support:**
  - Only reaching clears the seed gap. Fine-tunes that include on-policy states reach the goal more often than step 1250:
    on the executed path X2 gains +16 and X6 +12, and on the full trace v5 +20, X2 +16 and X6 +14. X3, the one
    fine-tune without on-policy states, gains -1 on the executed path.
  - No arm raises own-rule success over step 1250 beyond the gap (X2 +12, X2b +0), and no fine-tuned arm differs from
    X2 beyond it.
  - X2 is the best of six one-seed draws, whose expected maximum is about 28.
  - The window/keyframe gain and every keep or drop of X3, X5, X6 and X7 are unsupported.
  - FS1, which landed at 04:18 EST, sits inside X2's two seeds on every measure (own 20, executed-path oracle 41).
- **The per-episode bootstrap the line has used misleads on the own rule.** In simulation it calls two runs of one
  recipe different 14-39% of the time against a nominal 5%.
- **Recommended protocol: one run-level test, with the measure chosen by the arm's role.**
  - **Reference:** X2's recipe in 4 runs; each arm gets 3 runs.
  - **Reach arms** are read on oracle success along the executed path (the benchmark's OSR). They detect 10.9-11.5 of
    84 at 80% power, 6.6-7.5 with 252 fresh episodes, and 14.0 if reaching also carries a run-level shift.
  - **Stop arms and every adoption** are read on own-rule success. They detect 13.6-25.6 of 84.
  - **Cost per arm:** 3 hours of the 4-GPU block and 3.6 single-GPU trace hours.
- **Built, dry-checked, not submitted:**
  - X2 seeds 19 and 20, and X2 with seed 17 again (s17r);
  - traces of X2's and X2b's step-250 snapshots;
  - traces of the X2 + X2b weight average. Its CPU merge job (179912) finished at 04:04 EST after passing the byte
    self-test on X2's real weights. The soup is at `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_noise/soup_x2_x2b_s300_v1/`
    (weights sha256 `8cc6c9d9...`).
- **Next slot, in order:**
  1. the step-250 traces from 11:00 EST;
  2. the soup traces;
  3. X2 s19 in the 4-GPU slot after 15:30 EST, then its traces.

## 1. Anatomy of X2 against X2b
Source: `stage/nav_noise/noise_anatomy.py` -> `logs/nav_noise/noise_anatomy.txt` / `.json`.

| | X2b - X2 | X2b wins / X2 wins |
|---|---|---|
| own rule | -12 [-22, -2] | 7 / 19 |
| walk rule | -7 [-15, +1] | 6 / 13 |
| oracle, full 200-step trace | -5 [-15, +6] | 12 / 17 |
| oracle on the executed path (within 3 m at or before the own STOP) | -6 | 13 / 19 |

- **Paths.** The action streams part at step 5 (quartiles 1-8, 90th percentile 16). Not one episode runs identically
  for 200 steps. Evaluation is deterministic (step 1250 traced twice: 56 of 56 stop traces identical), so every
  difference comes from training.
- **The 26 own-rule flips:**
  - 14 reach flips. X2 wins 10, X2b 4. The loser's closest approach has a median of 7.8 m and is under 5 m in only 2.
  - 12 stop-timing flips on episodes both seeds reach. X2 wins 9. The loser fires after leaving the goal or is never
    within 3 m when it fires (5), fires before arriving (5), or never fires (2).
- **The STOP head on its own path:**

| | p_stop < 1 m | fires (p >= 0.5) < 1 m | fires 1-3 m | fires > 5 m | AUROC < 1 m | AUROC < 3 m | stops | median d at STOP |
|---|---|---|---|---|---|---|---|---|
| X2 | 0.339 | 0.305 | 0.108 | 0.052 | 0.735 | 0.655 | 61 | 3.16 m |
| X2b | 0.261 | 0.219 | 0.071 | 0.047 | 0.602 | 0.605 | 62 | 8.52 m |

- **Calibration and path length.**
  - Steps with p_stop >= 0.7 lie within 3 m of the goal 41% of the time for X2 and 27% for X2b; in the 0.3-0.5 band the
    shares are 27% and 15%.
  - Both seeds stop at a similar point: median 53 vs 56 steps, 9.9 vs 10.9 m walked, against a median shortest path of
    9.0 m.
  - The final distance at step 200 averages 9.2 vs 9.9 m.
  - On ground-truth frames of the same 84 episodes, the training job's own validation agrees across seeds: terminal
    STOP AUROC 0.886 vs 0.890. The median terminal p_stop is lower for X2b (0.41 vs 0.29).
  - The best single threshold in hindsight (0.05-0.95) gives X2 31 and X2b 20.
- **Goal entries after the agent's own STOP.** The full-trace oracle counts these entries, though the deployed agent
  never executes them: step 1250 8, v5 17, X2 8, X2b 9, X3 16, X5 11, X6 10, X7 7.

**Which measures hold still across seeds.** The gap is given in units of the SD of the six one-seed fine-tunes (v5, X2,
X3, X5, X6, X7).

| measure | X2 | X2b | gap / arm SD | paired z | per-episode r (X2, X2b) | median r (X2, other arms) |
|---|---|---|---|---|---|---|
| own-rule success | 30 | 18 | 2.36 | -2.42 | 0.28 | 0.37 |
| own success averaged over thresholds 0.3-0.7 | 28.9 | 16.8 | 2.53 | -2.84 | 0.33 | 0.45 |
| walk-rule success | 33 | 26 | 2.01 | -1.62 | 0.52 | 0.65 |
| oracle success on the executed path | 45 | 39 | 1.01 | -1.06 | 0.24 | 0.46 |
| oracle success, full trace | 53 | 48 | 0.94 | -0.93 | 0.28 | 0.48 |
| reached within 1 m | 36 | 34 | 0.50 | -0.35 | 0.22 | 0.38 |
| closest approach, mean m | 3.74 | 3.85 | 0.33 | 0.21 | 0.26 | 0.55 |
| distance at own STOP (step 200 if none), m | 7.50 | 8.64 | 1.74 | 1.57 | 0.31 | 0.45 |
| closed-loop AUROC p_stop vs < 1 m | 0.735 | 0.602 | 4.29 | | | |
| median distance at STOP, m | 3.16 | 8.52 | 2.86 | | | |
| p_stop mean beyond 5 m | 0.129 | 0.129 | 0.02 | | | |
| open-loop terminal STOP AUROC (ground-truth frames) | 0.886 | 0.890 | 0.38 | | | |
| expected success if STOP were sampled at p_stop | 5.6 | 4.7 | 0.68 | -1.13 | 0.72 | 0.72 |

- **Stable:** reaching as a distance; far-from-goal firing; the STOP head on fixed ground-truth frames.
- **Unstable:** every success count that depends on the STOP decision or the walked length; the STOP head on the
  policy's own near-goal views.
- **In between:** oracle success, full or executed.
- **Per-episode agreement.** X2 agrees with X2b less than with the median other arm on every measure but one
  (sampled-stop success, where the two are equal). The other arms all share X2's seed 17, so the seed carries
  episode-level structure. That is weak evidence that pairing by seed could help (correlations near 0.3, SE about 0.1).

## 2. The arms as noisy replicates
- **Fixed and in-play episodes.** Most episodes are fixed by the episode:

| outcome | no arm ever succeeds | every arm succeeds | in play (of 84) |
|---|---|---|---|
| own rule | 29 | 3 | 52 (49 across the seven fine-tuned runs) |
| walk rule | 37 | 6 | 41 |
| oracle, full trace | 8 | 17 | 59 |
| oracle, executed path | 14 | 8 | 62 |

  One scene (VLzqgDo317F) holds 10 of its 17 episodes that no fine-tuned run solves.
- **Run-total SD².** The table splits SD² into the sum of per-episode variances (independent flips) and the cross-episode
  covariance (signed). A shift shared by every episode of a run produces covariance; so can scene effects and recipe
  differences. The split describes the data and does not locate the cause.

| runs treated as replicates | own | walk | oracle, full | oracle, executed |
|---|---|---|---|---|
| X2 family (X2, X2b, X5, X6, X7) | SD 4.67: 10.9 + 10.9 | 3.81: 7.7 + 6.8 | 3.58: 11.5 + 1.3 | 4.04: 12.5 + 3.8 |
| seven fine-tuned runs (adds v5, X3) | 4.95: 11.0 + 13.5 | 3.20: 7.7 + 2.6 | 4.86: 11.8 + 11.9 | 5.46: 12.8 + 17.0 |
| X2 / X2b pair alone | 8.49: 13.0 + 59.0 | 4.95: 9.5 + 15.0 | 3.54: 14.5 - 2.0 | 4.24: 16.0 + 2.0 |

- **Same draws versus another seed.** X2 and X5 share every draw and differ only in a loss weight. They disagree on 17
  own-rule episodes; X2 and X2b disagree on 26. The median over fine-tuned pairs is 22 (range 15-27).

## 3. Corrected reading of the eight arms
- **Rule.** The rule fixed before X2b existed is `stage/nav_replan/x2b/x2b_reading_rule_v2.txt`. "Beyond" means
  |D| >= MRD (own 24, walk 14, oracle 11) and the paired 95% interval excludes 0. That rule was written for comparisons
  against X2, so the step-1250 columns apply it descriptively.
- **The executed-path oracle** had no fixed bar; it is shown with intervals only.

| arm | own vs X2 | walk vs X2 | oracle vs X2 | vs step 1250: own / walk / oracle / executed-path oracle | vs the two-seed X2 mean 24 / 29.5 / 50.5 |
|---|---|---|---|---|---|
| step 1250 | -12 [-22, -2] within | -15 [-24, -6] **beyond** | -16 [-26, -6] **beyond** | - | -6 / -11.5 / -13.5 |
| v5 | -5 within | -8 within | +4 within | +7 / +7 / **+20** [+10, +30] / +11 [+0, +22] | +1 / -4.5 / +6.5 |
| X2b | -12 within | -7 within | -5 within | +0 / +8 / +11 [+0, +22] / +10 [-1, +21] | -6 / -3.5 / -2.5 |
| X3 | -15 within | -6 within | -9 within | -3 / +9 / +7 / -1 [-12, +10] | -9 / -2.5 / -6.5 |
| X5 | -9 within | -5 within | -8 within | +3 / +10 / +8 / +5 | -3 / -1.5 / -5.5 |
| X6 | -6 within | -8 within | -2 within | +6 / +7 / **+14** [+4, +24] / +12 [+1, +22] | +0 / -4.5 / +0.5 |
| X7 | -10 within | -10 within | -8 within | +2 / +5 / +8 / +9 | -4 / -6.5 / -5.5 |
| X2 | - | - | - | +12 / **+15** [+6, +24] / **+16** [+6, +26] / +16 [+6, +26] | +6 / +3.5 / +2.5 |
| FS1 (landed 04:18 EST) | -10 [-18, -3] within | -4 within | -3 within | +2 / +11 [+3, +19] / **+13** [+3, +23] / +12 [+2, +22] | -4 / -0.5 / -0.5 |

- **FS1** landed at 04:18 EST (its own verdict: NULL). It sits inside X2's two seeds on every measure, and its
  executed-path oracle of 41 is 1 below the two-seed X2 mean of 42. A single seed shows no sign that the tenfold
  demonstration pool changes reaching or stopping.
- **X8** is added by `stage/nav_noise/late_arms_waiter.sh` when its read-out lands, as an `ARMS_REREAD` line in
  `logs/nav_noise/status.txt`.

**What is supported. This replaces the synthesis's keep-and-drop list.**
- **Supported:** 300-step fine-tunes of step 1250 that include on-policy states reach the goal more often than step 1250.
  X2 (+16 on both oracle measures), X6 (+14 full, +12 executed) and FS1 (+13 full, +12 executed) clear the bar; v5
  does on the full trace (+20).
- **Not isolated.** X3 fine-tunes without on-policy states and gains -1 on the executed path, which fits on-policy states
  being the lever. But X3 also changes the demonstration data, so the extra 300 updates are not separated from the
  on-policy states. A matched pair would separate them: X2's recipe with and without its on-policy half, on the same
  seeds.
- **Not supported:**
  - That any arm, X2 included, raises the benchmark's own-rule success over step 1250 (X2 +12, X2b +0; the bar is 24).
  - That the history window and keyframe weight help: X2 against v5 is +5 own, +8 walk, -4 oracle.
  - That X3, X5, X6 or X7 hurt. Every drop the synthesis recorded is inside the gap, including X7's own-rule loss.
  - That X2 is the best recipe. The seven fine-tuned runs average 21.9 own with SD 4.9. The best of six one-seed draws
    lands about 1.28 SD above the mean (28.2); X2 scored 30.
- **The combined recipe** rests on one finding: on-policy states. The window, the keyframe weight and the corrected
  frames stay in as defaults. FS1 (the demonstration pool) and X8 (the STOP label radius) can be read only under the
  protocol below.
- **Scope of this agreement.** It is an in-sample consistency check on the same 84 episodes, not a validation of the
  protocol.

## 4. Protocol
### Power, computed
Source: `stage/nav_noise/power.py` -> `logs/nav_noise/power_{own,walk,oracle,osr_exec}.txt`.
- **Model:**
  - episode difficulty from a beta-binomial fit to the X2-family outcomes;
  - a run-level logit shift shared by every episode of a run, then one Bernoulli draw per episode;
  - a recipe effect as a uniform logit shift;
  - fresh episodes redrawn for each simulated experiment, as routes of three instructions sharing one difficulty.
- **Calibration of the run shift.** The run-total SD on 84 episodes is calibrated to:
  - LOW: the X2-family pooled value;
  - HIGH: the X2/X2b pair alone;
  - MID: between the two.
  The achieved SD is printed beside each target. For reaching, all three calibrate to no shift, so a sensitivity
  scenario SHIFT imposes the own rule's LOW shift (tau 0.25 logit) on every measure.
- **Tests:**
  - single seeds use the line's paired episode bootstrap;
  - replicated designs use one test: a two-sample t-test across runs (unit = run). Distinct constant groups reject.
- **Cells** give the 80%-power difference in episodes of 84.

| design (candidate vs reference runs) | own LOW / MID / HIGH | executed-path oracle LOW-HIGH (SHIFT) | full oracle (SHIFT) | candidate cost: 4-GPU h / single-GPU trace h |
|---|---|---|---|---|
| 1 vs 1, episode bootstrap (current practice) | 18.0 / 21.1 / 21.4; false positives 0.14 / 0.24 / 0.39 | 15.8-15.9, FP 0.05-0.07 (16.9, FP 0.15) | 14.3-14.5, FP 0.04 (15.6, FP 0.15) | 1 / 1.2 |
| 2 vs 2 | 29.1 / 38.8 / > 40 | 22.4-23.1 (27.0) | 19.1-19.3 (23.7) | 2 / 2.4 |
| 3 vs 4 | 13.6 / 19.5 / 25.6 | 10.9-11.5 (14.0) | 9.6-9.7 (12.8) | 3 / 3.6 |
| 4 vs 4 | 12.0 / 17.5 / 22.6 | 9.7-10.2 (12.4) | 8.5-8.7 (11.3) | 4 / 4.8 |
| 6 vs 6 | 9.0 / 12.9 / 16.9 | 7.3-7.7 (9.5) | 6.5-6.6 (8.7) | 6 / 7.2 |
| 3 vs 4, 84 + 252 fresh episodes | 10.3 / 17.3 / 23.9 | 6.6-7.5 (11.1) | 5.3-5.4 (10.1) | 3 / 14.4 |
| 3 vs 4, 84 + 736 fresh episodes | 9.5 / 16.7 / 23.7 | 5.2-6.3 (10.3) | 3.5-3.6 (9.3) | 3 / 35.1 |
| 3 vs 4, each run traced at steps 250 and 300 (only if E3 measures low within-run correlation) | 11.4 / 18.1 / 24.0 | 8.1-8.9 (11.9) | 7.0 (11.0) | 3 / 7.2 |
| 3 vs 3 unpaired | 15.5 / 22.7 / 29.2 | 12.4-13.2 (15.8) | 10.9-11.1 (14.1) | 3 / 3.6 |
| 3 vs 3 paired by seed, shift correlation 0.8 | 19.0 / 22.0 / 25.4 | 17.4-17.8 (18.5) | 15.8-16.0 (17.1) | 3 / 3.6 |
| 6 vs 6 paired by seed, shift correlation 0.8 | 8.0 / 9.4 / 10.8 | 7.9 (8.6) | 7.4-7.5 (7.8) | 6 / 7.2 |

The walk rule's rows are in `logs/nav_noise/power_walk.txt` (3 vs 4: 10.8 / 12.4 / 14.0).

- **Seeds are the lever for the own rule.** A shift shared by every episode of a run does not average out over
  episodes. Under LOW, going from 84 to 820 episodes cuts the 3-vs-4 MDE only from 13.6 to 9.5; under HIGH, from 25.6
  to 23.7.
- **Episodes are the lever for reaching while its shift stays near zero.** Under SHIFT, fresh episodes help reaching
  only modestly (14.0 to 11.1). The fresh-episode gains are upper bounds: correlated outcomes within a route are not
  modelled.
- **Pairing by seed** removes only the shared shift and spends degrees of freedom.
  - It helps only when the shift dominates: with 3 pairs, 25.4 against 29.2 unpaired under HIGH.
  - Otherwise it hurts: 19.0 against 15.5 under LOW.
  - With 6 pairs it beats 6 unpaired runs in every scenario (8.0 vs 9.0 under LOW, 10.8 vs 16.9 under HIGH), but only
    if the shift correlation between same-seed runs of two recipes really is 0.8.
  - It also needs a seed to pin a run despite GPU nondeterminism (no deterministic algorithms are set in
    `train_nav_vla.py`). The s17r test measures only that repeatability within X2's recipe.
- **These numbers are conditional on the scenarios.** Real seed uncertainty is 1-4 df until E1 lands.

### More evaluation episodes
- **What exists.** The five held-out scenes hold 820 R2R-CE train episodes on 273 routes. Beyond the 84 there are 736:
  144 reuse the 84's routes, and 592 lie on 197 routes the 84 do not use.
- **Why they matter.** No training job selects on them. The 84's 4,840 ground-truth frames are the open-loop
  validation set behind each run's `best_bundle`, although the traces score the final step-300 bundle.
- **Cost.** About 51 s per episode on one GPU (X2b's 28-episode trace jobs took 23:41-23:56): 10.5 single-GPU hours per
  bundle for all 736, or 3.6 h for 252.
- **What is needed.** The trace evaluator admits only the frozen 84 ids (`TRAIN_CAL_DEV_EPISODE_ID_ORDER`), so a new
  evaluator tar with a second frozen list is needed. It is not built. It pays for reach power and for the confirmation
  below, and E1 decides whether own-rule power needs it.

### Recommended protocol (P1)
1. **Reference:** X2's recipe in 4 runs (s17, s18, plus s19 and s20), paid once: 2 slots and 2.4 trace hours. The
   checkpoint is the final step 300 for every run, fixed now.
2. **Each arm:** 3 runs on seeds 17, 18 and 19. The runs are not paired with the reference by seed.
3. **One test:** the two-sample t-test across runs, alpha 0.05 two-sided, read once after all of the arm's runs are
   traced. The measure is fixed before the arm runs, by its role:
   - **reach arms** (data, routes, on-policy coverage) are read on oracle success on the executed path (within 3 m at
     or before the own STOP, the benchmark's OSR). The full-trace oracle is a diagnostic only, because it also counts
     movement after the STOP the agent would have taken;
   - **stop arms** are read on own-rule success.
4. **Harm gate for reach arms.** A reach arm is carried forward as a base for later stop work only if the one-sided 90%
   lower bound of its own-rule difference from the reference stays above -6 of 84. That margin of 7 points is fixed
   now; it is not an MDE.
5. **Adoption** into the recipe needs the own-rule test against the reference to pass, whatever the arm's role.
6. **Confirmation.** Before any unseen-environment run, the adopted recipe and the reference are traced on the 592
   route-disjoint fresh episodes. They use new seeds, with the checkpoint, endpoints, margin and test frozen
   beforehand.
7. **Cost per arm:** 3 hours of the 4-GPU block (12 GPU-h) and 3.6 single-GPU trace hours. At one slot a day that is an
   arm every three days.
8. **What it cannot see:**
   - own-rule differences under about 14 (LOW) to 26 (HIGH) episodes of 84;
   - reach differences under about 11-14;
   - effects concentrated on a few episodes (power assumes a uniform shift);
   - seed-by-route effects;
   - anything specific to unseen environments.
9. **Conditional upgrades** (`stage/nav_noise/reading_rules_v2.txt`):
   - if E3 measures a within-run correlation r <= 0.5 with no drift (|D| <= 6) in both runs, development read-outs trace
     every run at steps 250 and 300 and average the two;
   - if E2 reads SOUP_BETTER and the s19 + s20 soup repeats it, soups become a variance-reduction candidate.

### Rejected options
- **More episodes as the own-rule lever.** The own rule's co-varying part is half or more of its spread. Fresh episodes
  stay for reaching and confirmation.
- **Pairing by seed now.** See above.
- **Full-trace oracle as the reach measure.** It rewards movement after the agent's own STOP: 17 such episodes for v5,
  8 for X2.
- **Other stable measures that score something the benchmark does not:**
  - expected success under sampled stopping: stable (r 0.72), but it scores a policy that stops by sampling p_stop;
  - closest approach: a stable mean, but it rewards reaching without stopping;
  - open-loop STOP AUROC on ground-truth frames: stable, but blind to the closed-loop STOP failure that separated the
    seeds.
- **Threshold recalibration.** X2b's best threshold in hindsight reaches 20. Choosing it on the 84 would also tune on
  the scoring panel.
- **Longer fine-tunes or a lower learning rate at fixed data.** They change the recipe whose noise is being measured, at
  2-4x the cost per run. Deferred until E1-E3 locate the noise.
- **EMA or dense checkpoint averaging.** It needs a trainer change: runs keep only steps 250 and 300, and each
  validation pass costs 2-3 min. E3 tests the idea for free first.
- **Re-tracing a bundle.** Evaluation is deterministic.
- **Randomised evaluation** (temperature, start-pose jitter). It changes the benchmark's deterministic agent.

## 5. Experiments built (not submitted unless stated)
- **Reading rules:** `stage/nav_noise/reading_rules_v1.txt` (sha256 `f682af09...`), amended after the cross-check by
  `reading_rules_v2.txt` (`e467fb97...`). Both were fixed before any of these experiments produced an output.
- **Reader:** `stage/nav_noise/read_noise_series.py`. Its dry test with stand-in traces is
  `logs/nav_noise/tests/read_noise_series_v2_drytest.txt`.
- **Input checks (rule 0)** cover EVAL_COMPLETE, parity, the frozen manifest, and the run-summary comparison
  `compare_run_summary_seed.py` (test `logs/nav_noise/tests/rule0_input_checks.log`, PASS).
- **Results** are fetched with `bash stage/nav_noise/fetch_noise_traces.sh <arm>`.

| id | what | why | exact command | queue | cost |
|---|---|---|---|---|---|
| E3 | traces of X2's and X2b's step-250 snapshots (`best_snapshots/step_250_ee4608fcbca6`, `step_250_a12efc09f3a5`; READY markers checked against the listing) | how far outcomes move within a run over the last 50 steps (learning rate 12% -> 5% of peak); within-run correlation r | `for a in x2s250 x2bs250; do for p in 0 1 2; do bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_noise/go_noise_trace.sh nav_${a}t_p${p}_gen submit; done; done` | general, 1 GPU, 58 min limit | 2.4 single-GPU h, no training |
| E2 | the X2 + X2b weight average | does averaging keep or beat the better seed | merge: CPU job **179912 submitted by this lane** (preempt, 8 CPUs, no GPU; COMPLETED 26:20 on orchard-community-2, `EXPERIMENT_READY soup` 04:04 EST); traces: `for p in 0 1 2; do bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_noise/go_noise_trace.sh nav_soupt_p${p}_gen submit; done` | general, 1 GPU | 1.2 single-GPU h + about 1 CPU-node hour |
| E1a | X2 with SEED=19 | third run of the recipe | `bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_noise/dry_x2_seed.sh 19 s19 && timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore/bA_v6op_s19/submit.sh`, then `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release <jobid>'`; after TRAIN_COMPLETE: `for p in 0 1 2; do bash .../stage/nav_noise/go_noise_trace.sh nav_x2s19t_p${p}_gen submit; done` | advanced, 4 GPUs, 02:20:00, held; traces general | 1 h block (4 GPU-h) + 1.2 h |
| E1b | X2 with SEED=20 | fourth run: E1's decisions are issued only at four runs | the same with `20 s20`, `bA_v6op_s20`, `nav_x2s20t_*` | the same | the same |
| E1c | X2 with SEED=17 again (new prefix `..._s17r_k300`) | repeatability within the recipe under GPU nondeterminism | the same with `17 s17r`, `bA_v6op_s17r`, `nav_x2s17rt_*` | the same | the same |

**Checks.**
- **Seed jobs:** `dry_x2_seed.sh` PASS for all three, 03:26-03:29 EST. Each `env.sh` equals X2's after reversing the
  seed, run id, job name and time/hold substitutions. The helper block equals X2's, the code tar's bytes hash to
  `c29f33b9...`, and each output prefix is empty.
- **Trace jobs** (18 job directories under `logs/nav_noise/traces/`):
  - `dry_trace_noise_env.py` PASS for all 18: each `env.sh` equals X2's trace `env.sh` up to bundle, run id, output and
    job name;
  - the gated dry runs passed for one job of each kind, 03:31-03:35 EST (`logs/nav_noise/dry_traces.log`).
- **Soup merge** (`stage/nav_noise/soup/merge_bundles.py`, numpy only):
  - Averaging is sound for this format. The safetensors headers of X2, X2b, both step-250 snapshots and the step-1250
    init are byte-identical: 803 tensors (731 BF16, 72 F32), contiguous, no integer buffers. Both runs fine-tune the
    same init for 300 steps.
  - The rule: a float64 sum, then round-to-nearest-even back to bf16 or f32.
  - Tests: synthetic byte tests pass 14/14 (bitwise equal to torch, avg(A, A) = A, refusals;
    `logs/nav_noise/tests/test_merge_bundles_run3.log`). The end-to-end job rehearsal with a fake gcloud passes 14/14
    (`logs/nav_noise/tests/test_soup_job_run2.log`).
  - The real job pinned the three weight sha256s and passed the byte-identity self-test on X2's real weights:
    avg(X2, X2) hashes to X2's own `47f055e9...`, with 0 of 9,419,931,896 elements changed
    (`logs/nav_noise/soup_v2/remote_selftest.json`).
  - It wrote a READY marker with recursive hashes (the evaluator re-verifies every file), uploaded create-only, and wrote
    TRAIN_COMPLETE last.
  - The soup differs from X2 in 4,441,859,586 elements, all inside the parents' hull.
  - **Merge diagnostics** (`logs/nav_noise/soup_v2/remote_merge_report.json`): the two seeds' updates from step 1250 are
    nearly orthogonal in the language model (cosine 0.16; each update is 1.0% of the weight norm, and X2 and X2b differ
    by 1.3%). They are more aligned in the navigation heads (cosine 0.52; updates 3.8%). The soup therefore keeps the
    shared direction and shrinks each seed's own direction: the language-model update norm falls to about 0.76 of a
    single run's, the heads' to about 0.87.
  - Death watch: `stage/nav_noise/soup/watch_soup.sh 179912`.
- **Fallback if 179912 fails:** `logs/nav_noise/soup_general/submit_soup.sh` (CPU only on general) or
  `soup_general_gpu/`. The orchestrator submits either one; this lane may not.

## 6. The next navigation slot
Order and the decision each result feeds:
1. **Trace queue from about 11:00 EST: E3.** Submit the six step-250 jobs, three at a time; the go script stops at 5 of
   our jobs on general. About 2.5 h of queue time.
   - **Decision:** whether development read-outs trace two checkpoints per run (r <= 0.5 and no drift in both runs).
2. **Trace queue, next: E2.** The soup has been ready since 04:04 EST. Three jobs, about 72 min.
   - **Decision:** BROKEN drops soups. BETTER is repeated on the s19 + s20 soup.
3. **4-GPU block after 15:30 EST: E1a (X2 s19).** Its traces follow on the queue (72 min) once TRAIN_COMPLETE lands.
   - **Decision:** a third run of the recipe, read descriptively; E1 makes no decision at three runs.
4. **Next 4-GPU slot: E1b (s20).**
   - **Decision:** the E1 rules fix runs per arm, whether fresh episodes are bought (or INCONCLUSIVE), and whether
     X2's 30 was a high draw.
5. **Then E1c (s17r).**
6. **Then the first protocol arm.** FS1 is a reach arm, read on the executed-path oracle; X8 is a stop arm, read on the
   own rule. Each needs two more seeds before it can be adopted. Their single-seed read-outs count only through the
   `ARMS_REREAD` lines.

## 7. Risks
- **Variance estimates rest on 1-4 df.**
  - The X2-family pooling assumes five recipes equal in expectation.
  - The pair-only figure has 1 df.
  - The power figures are therefore conditional on the scenarios and SHIFT. E1 replaces them.
- **The 84 episodes are development data.** They selected X2, shaped the measure roles, the variance targets and the
  E2/E3 bars, and their ground-truth frames pick each run's `best_bundle`. The protocol's verdicts need the frozen
  confirmation on route-disjoint fresh episodes and new seeds.
- **The power model assumes a uniform logit shift.** An effect concentrated on the in-play episodes or on one scene has
  different power. The beta-binomial fit shrinks never-solved episodes towards 0.07, which overstates episode-level
  noise a little and understates the shift.
- **The soup job runs on `preempt`.** It can be preempted (`--no-requeue`); the watch then writes BLOCKED, and a
  resubmission is by hand (at most one more CPU job).
- **Queue contention.** FS1 p2 and X8's traces share the single-GPU queue this morning.
- **Multiple arms against one reference.** Reading several arms against one reference raises the chance of a false
  adoption. Adoptions therefore also need the frozen confirmation.

## 8. Cross-check
- **Run.** Codex `gpt-6.2-astra`, high effort, read-only, under `lanemsg spatial_v2_v11/nav_noise_codex`, 03:44-03:50
  EST: **FIX-FIRST** (`stage/nav_noise/codex_read/final_noise_v1.md`).
- **Main objection.** The 84 episodes and these eight arms shaped the protocol, so its power figures are conditional.
  The proposed reach measure also rewards reaching after the agent's own STOP.
- **Answer.** Accepted. The reach role now reads the executed-path oracle. One run-level test is used, with decisions
  only at four reference runs. Power carries a positive-shift sensitivity. Confirmation is frozen onto route-disjoint
  fresh episodes and new seeds.

| # | finding (severity) | answer |
|---|---|---|
| Q1 | the simulator puts the seed effect at the right level; the numbers are conditional on assumptions the arms cannot establish | accepted; fixes in rows 1-4 |
| Q2 | the full-trace oracle rewards movement after the agent's own STOP (X2 8 episodes, v5 17); an MDE is not a harm margin | fixed: the reach role reads the executed-path oracle; the harm gate is a prespecified non-inferiority margin of 6/84 (one-sided 90%) |
| Q3 | the old rule reproduces the table; extending it to step 1250 cannot separate on-policy data from 300 extra updates; agreement is in-sample | accepted: the on-policy claim is worded as not isolated, and a matched with/without pair is named as the test |
| Q4 | the 84 served as development data (X2 selection, roles, variance targets, bars, best_bundle) | accepted: confirmation is frozen on the 592 route-disjoint fresh episodes with new seeds and a final-checkpoint policy |
| 1 | MAJOR: LOW/MID/HIGH do not bracket; the oracle scenarios are all zero-shift | fixed: achieved SD printed; SHIFT scenario (tau 0.25) on every measure; numbers quoted with it |
| 2 | MAJOR: the variance split measures covariance, not cause | fixed: relabelled SD² = per-episode variance + signed covariance; the STOP-head reading rests on the closed-loop STOP statistics |
| 3 | MAJOR: the power table and decision rules used different tests; decisions at three runs; zero-SE handling | fixed: one run-level t-test; E1's runs-needed by the t approximation at the SD and its 90% upper bound; decisions only at four runs; zero SE with distinct groups rejects |
| 4 | MAJOR: pairing and fresh-episode gains unvalidated | partly fixed: fresh panels redrawn per simulation as routes of three; the pairing statement corrected; s17r is repeatability only. Not fixed: seed-by-route effects (the gains are upper bounds) |
| 5 | MAJOR: E3 flip counts cannot justify halving variance or skipping pairing | fixed: E3 labels are descriptive; averaging needs a measured r <= 0.5 and no drift; s17r is never skipped; claims stay on the final checkpoint |
| 6 | MAJOR: reading-bar gaps (E2 neutral cases, E1 middle band, high-draw timing) | fixed in `reading_rules_v2.txt`: E2 bars disjoint and exhaustive, with repetition required; E1 INCONCLUSIVE band and four-run decision time; descriptive re-read band |
| 7 | NOTE: the soup merge is sound and the byte test is real; report the production self-test | production self-test PASS: avg(X2, X2) = X2 byte for byte (sha256 `47f055e9...`, 0 elements changed); `logs/nav_noise/soup_v2/remote_selftest.json` |
| 8 | NOTE: the job definitions match X2; check actual-run equivalence before scoring | fixed: rule 0 (run-summary comparison, parity, manifest, EVAL_COMPLETE) in the reader, tested |

## 9. Status and files
- **Status lines:** `logs/nav_noise/status.txt` (STARTED, NOISE_ANATOMY, SOUP_MERGE_SUBMITTED, EXPERIMENT_READY x5,
  ARMS_REREAD, PROTOCOL, CROSSCHECK_STARTED, CROSSCHECK).
- **Detached processes on trinity-2-18:**
  - `stage/nav_noise/soup/watch_soup.sh 179912`, which writes EXPERIMENT_READY soup or BLOCKED;
  - `stage/nav_noise/late_arms_waiter.sh`, which wrote FS1's ARMS_REREAD at 04:20 EST, still waits for X8, and gives
    up after 24 h.
- **Code:**
  - `stage/nav_noise/`: arms.py, noise_anatomy.py, power.py, make_x2_seed_job.sh, dry_x2_seed.sh,
    make_trace_job_noise.sh, go_noise_trace.sh, dry_trace_noise_env.py, fetch_noise_traces.sh, read_noise_series.py,
    compare_run_summary_seed.py, reading_rules_v1.txt and v2 with their sha256, late_arms_waiter.sh, codex_read/;
  - `stage/nav_noise/soup/`: merge_bundles.py, soup_job.sh, make_soup_submit.sh, watch_soup.sh, the tests,
    fake_gcloud.sh.
- **Jobs:** `logs/nav_explore/bA_v6op_{s19,s20,s17r}/` and `logs/nav_noise/traces/nav_*t_p*_gen/`.
- **Records:** `logs/nav_noise/` (noise_anatomy, power_*, run_meta/, bundle_meta/, tests/, soup_v2/, soup_events.txt).
- **GCS writes:** only `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_noise/soup_x2_x2b_s300_v1/`, by job 179912.
- **Copy:** `/data2/jjyeung/agent_project_data/distill_design/NAV_NOISE_FLOOR_20261203.md`.
