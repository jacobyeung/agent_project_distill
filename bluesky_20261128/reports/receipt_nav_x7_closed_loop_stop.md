# Receipt: why the STOP head fails in closed loop after X2, the ceiling of inference-time rules, and arm X7

Lane `spatial_v2_v11/nav_x7_closed_loop_stop`, trinity-2-18, 2026-12-02 04:56 ET onward. Paths are relative to
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Event file: `logs/nav_x7/status.txt`. All numbers below come from
files (no new job besides X7 and its automatic traces and probe); nothing reads an unseen-environment split.

## Status
- **X7 is job `179133`** (`a15_navx_bA_v7sp`), submitted 05:32:29 ET, verified `PENDING JobHeldUser`, `advanced`, 4 GPUs,
  limit 2:20:00. This lane did not release it. Release:
  `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release 179133'`
- A detached death watch, a gated trace submitter, a probe queue and a probe finisher run (section 6). At the
  orchestrator's note on the X5 tooling bug, the submitter, probe queue and finisher were replaced at 06:13 ET by
  corrected copies (`*_x7b.sh`) that match only event lines and never give up while the job is pending or running; none
  of the old three had fired.
- The Codex cross-check ran 06:20-06:33 ET: FIX-FIRST, but no finding shows a wrong label, a leak or a bug in the run
  (navmesh geodesics confirm every label); the job is kept as submitted, and a threshold-free reading rule was added
  (section 7).
- X3's read-out (06:10 ET) misses every stop bar, so by the rule stated at 05:16 ET X7 ranks first and X4 unchanged is
  not the next arm for stopping (section 3).

## 1. Why the head passes offline and fails in closed loop
Scripts `stage/nav_x7/stop_cause.py`, `stop_cause_extra.py`; outputs `logs/nav_x7/stop_cause.txt`,
`stop_cause_extra.txt`, `limit_oscillation_x2.txt`. Closed-loop rows: the 84 `train_cal_dev` episodes x 200 steps of
X2, v5 and step 1250. Ground-truth rows: the instruction probe's per-frame outputs on the same 84 episodes' 4,840
ground-truth frames (X2, v5 and step 1250).

**Cause.** The STOP head recognises a goal from the demonstration's own final view and the progress along the route, not
from the place. Three findings carry this:
1. **It does not pass offline either, per episode.** The pooled AUROC (X2 0.886 terminal) ranks far frames below near
   frames, and an odometer alone already scores 0.866 on the same frames. Per episode, X2's head reaches p_stop >= 0.5
   within the last 1 m on 49 of 84 ground-truth paths (its own probe, job 179103; v5: 44, step 1250: 48), so with perfect
   navigation it would stop correctly on 49/84; X2's validation median p_stop at the final ground-truth frame is 0.39.
2. **View or route, not place.** 96% of the 5,610 demonstration STOP frames face within 45 deg of the route's final
   heading (0.4% more than 90 deg away), and every one arrives along the route. On the policy's own states within 1 m of
   the goal (the step-1250 policy's on-policy shards, training scenes, poses stored), the step-1250 head fires when the
   agent arrived along the route (detour < 2 m: median p_stop 0.82 facing within 45 deg, 0.86 facing farther, n = 24) or
   faces the demonstration's final heading (detour >= 2 m, within 45 deg: 0.83); it fails when both are off (detour
   >= 2 m and facing more than 45 deg away: 0.18, n = 99). Either cue alone suffices; the place alone does not.
3. **The closed-loop failures follow** (`logs/nav_x7/early_stops_at_stop_step.txt`). X2 reaches 3 m on 53 episodes and
   fails on 23 of them. 8 stop too early, early in the episode after leaving the route: at the STOP, a median 5.9 m
   walked (0.66 of the shortest path), 8.7 m from the goal, 6 of 8 more than 2 m off the route; an off-route view fires
   the head. 10 stop too late: they pass the goal on-route (detour about 0.2 m at the pass) and fire later at a median
   14.6 m walked (1.63 times the shortest path), 7.8 m from the goal: the progress cue. 5 never stop. Of the 15 late or
   never, 10 pass the goal at 1-3 m without entering the 1 m STOP radius, where every label says
   "continue", and 9 have goals X2's own head does not recognise even on ground truth (max p_stop over the last 1 m
   below 0.5, from X2's probe); every one of the 15 is one or the other. Among X2's 30 successes, 10 goals are
   unrecognised on ground truth and 13 are one or the other.

| distance to goal (X2, closed loop) | states | median p_stop | share p_stop >= 0.5 | median walked | median detour |
|---|---|---|---|---|---|
| 0-1 m | 695 | 0.163 | 0.305 | 13.0 m | 5.2 m |
| 1-2 m | 876 | 0.129 | 0.137 | 13.6 m | 5.9 m |
| 2-3 m | 1,425 | 0.084 | 0.091 | 11.3 m | 5.3 m |
| 3-5 m | 2,279 | 0.077 | 0.065 | 13.3 m | 8.4 m |
| > 5 m | 11,525 | 0.065 | 0.052 | 11.6 m | 9.5 m |

**Training coverage (stop-target states by source and band).** Demonstrations (998 episodes, 57,909 frames): 5,507
frames within 1 m, all STOP targets, all at the route end (walked/own length 0.9-1.0). v5 on-policy states (X2's other
half; 150 episodes, 22,387 states): 452 within 1 m (2.0%), from 45 of the 150 episodes; 281 of them arrive on-route
(detour < 2 m), 123 face more than 45 deg off the final heading. X3's DART data: 6,616 STOP states (29%), 39% facing
more than 90 deg off.

**Place discrimination net of odometry** (AUROC of p_stop for "within 1 m" inside bands of distance walked):

| walked | X2 closed loop | X2 ground truth, own instruction | X2 ground truth, other scene's instruction | v5 closed loop | v5 ground truth, own |
|---|---|---|---|---|---|
| 4-8 m | 0.847 | 0.846 | 0.691 | 0.856 | 0.856 |
| 8-12 m | 0.693 | 0.802 | 0.642 | 0.757 | 0.801 |
| 12-16 m | 0.617 | 0.901 | 0.612 | 0.748 | 0.920 |
| > 16 m | 0.624 | (7 positives) | | 0.610 | (7 positives) |

In closed loop the head separates the goal as well as on ground truth when the agent arrives early (4-8 m), and drops
to the level of the wrong instruction after long, detoured walks.

**Rejected or minor.**
- *Instruction-blindness of the STOP head:* rejected. Another scene's instruction drops ground-truth recognition from
  49/84 to 11/84 (X2; near-1 m AUROC 0.916 -> 0.790), from 44 to 16 (v5) and from 48 to 32 (step 1250), and the stop
  logit near the goal moves by a median 1.27 (X2; v5 1.19, step 1250 0.78). The
  head reads the instruction; it does not recognise the goal without it. (The move head is the one that ignores it.)
- *History length or distance walked:* reduced by X2 but not gone. Far from the goal p_stop >= 0.5 rises with distance
  walked (0% -> 9%; step 1250: 0% -> 36%), and the 10 late stops fire at 1.63 times the shortest path; within 1 m p_stop
  does not rise with walking (median 0.28 -> 0.16), and the early stops come after short walks, so the progress cue
  explains the late stops only.
- *The 200-step limit and oscillation:* minor. The 5 never-stop episodes passed the goal by step 155. Of the 31 episodes
  that never come within 3 m, 3 were still closing in at step 200; the rest were blocked (median 70% of forwards blocked
  in their last 30 steps). Left-right reversals near the goal: 0 of 266 consecutive turn pairs.

**What would overturn it.** X2's own probe recognising most goals on ground truth (>= 60/84) would have moved the weight
from recognition to closed-loop state shift; it recognises 49. A closed-loop arm whose STOP data cover every heading
that still leaves p_stop flat within 1 m would overturn the view finding; X3 (below) raises it instead. The view-or-route
evidence comes from the step-1250 head on training scenes; X2's traces store no pose, so it is not measured on X2
itself. The decisive probe (from the cross-check): at fixed near-goal poses and a fixed instruction, rotate only the
final view, then change only the history.

**X3 as a test of this cause** (read after the X7 design was fixed; `logs/nav_x7/readout_x3_vs_x2.txt`,
`stop_cause_x3_x2probe.txt`, `x3_failure_classes.txt`, `stop_label_timing_by_source.txt`; X3's traces fetched into
`logs/nav_x7/x3_results/`). X3 trains X2's recipe on DART data, whose 6,616 STOP states view each goal from every
heading but sit late in their episodes (step median 112 against 74 for all states; 10.8 m walked against 7.2 m;
97% come after the first arrival, in the post-goal wander). Both halves of the cause show:
- *Views:* within 1 m of the goal X3's median p_stop rises from X2's 0.16 to 0.44 (share >= 0.5: 0.31 -> 0.45), and it no
  longer drops after detours (0.43 / 0.37 / 0.58 / 0.34 by detour band, against X2's 0.36 / 0.11 / 0.14 / 0.11).
- *Progress:* far from the goal p_stop >= 0.5 now rises with distance walked from 2% (under 4 m) to 31% (beyond 12 m),
  against X2's 0% -> 9%; within walked bands the goal separation falls (AUROC 0.69 / 0.64 / 0.60 / 0.56 against X2's
  0.85 / 0.69 / 0.62 / 0.62).
- *Net:* own rule 15/84 against its walk rule's 27, AUROC 0.678 (X2 0.735), median STOP distance 8.74 m, 16 too-early
  stops (X2: 8), oracle 44/84 (X2: 53); paired against X2, -15 episodes [-24, -6]. Multi-view STOP labels raise firing at
  the goal, but labels that correlate with progress teach the head to fire late in any episode.

## 2. Ceiling with the head as it is (no training)
`stage/nav_x7/stop_ceiling.py` (12 rule families, grids fixed before evaluation) and `stop_ceiling_nested.py`; outputs
`logs/nav_x7/stop_ceiling.{txt,json}`, `stop_ceiling_nested.{txt,json}`. Each rule uses only causal quantities (p_stop,
predicted remaining distance, path walked, commanded forwards, step); success = goal distance < 3 m at the rule's STOP.
"LOSO" = parameters chosen on the other 4 of the 5 held-out training scenes, applied to the fifth, summed (ties: median
grid point). The suppressed trace equals the real rule up to the first STOP, so the counts are exact.

| rule (X2's trajectories; walk rule 33/84, oracle 53/84) | LOSO (honest) | in-sample best (upper bound) |
|---|---|---|
| own rule p_stop >= 0.5 | 30 | - |
| p_stop >= tau | 26 | 32 (tau 0.44) |
| predicted remaining <= r | 27 | 33 (r 1.2 m) |
| walked >= k (re-tuned walk rule) | 32 | 34 (8.5 m) |
| commanded forwards >= k / step >= s | 29 / 32 | 33 / 32 |
| p_stop >= tau and walked >= k | 36 | 40 (0.275, 8.0 m) |
| predicted remaining <= r and walked >= k | **37** | 39 (1.5 m, 7.5 m) |
| p_stop >= tau and predicted remaining <= r | 32 | 35 |
| p_stop >= tau for m steps / EMA of p_stop | 28 / 26 | 31 / 31 |
| p_stop >= tau or walked >= K; (p_stop and walked >= k) or walked >= K | 32; 30 | 34; 37 |
| **nested LOSO (family and parameters chosen on 4 scenes)** | **36** | - |

**No honest rule beats the walk rule by 5.** The best single family, "predicted remaining distance <= 1.5 m and at least
7.5 m walked", gets 37/84 (+4), but its family was chosen after seeing all 84; choosing the family by LOSO too gives
"p_stop >= 0.275 and at least 8.0 m walked", 36/84 (+3). The head adds 3-4 episodes to an odometer at most, and only
when gated by one. Calibration cannot carry X2; the head itself must change. (For v5, an EMA of p_stop reaches 30 vs
walk 25 by per-family LOSO, but the nested LOSO gives 25; for step 1250, at most +4.)

## 3. Training changes, ranked (criteria stated before any test)
| rank | change | evidence | cost | cheapest kill test | success |
|---|---|---|---|---|---|
| 1 | **(a) Instruction-conditional STOP pairs, built as X7.** Two training episodes A, B of one scene where A's goal node is an interior node of B's route. K1: B's frames at A's goal + A's instruction -> STOP 1; K2: A's route-end frames + B's instruction -> STOP 0; K3: B's frames >= 3.5 m from A's goal + A's instruction -> STOP 0; each with its factual twin (same frames, own instruction, own targets); swapped items train STOP only | recognition fails on ground truth (X2: 49/84) and depends on the instruction (11/84 without it); 9 of X2's 15 late/never failures have goals X2 does not recognise on ground truth (10 of its 30 successes); K1 shows 211 goal nodes from other routes, 64% of its frames facing more than 90 deg off the demonstration's final heading | no new data; 333 lines of code + table; ~4 GPU-h fine-tune + 1.3 GPU-h traces + 0.2 GPU-h probe | X7's instruction probe on ground-truth frames: recognition (max p_stop over the last 1 m >= 0.5) not up by >= 8/84 over X2, and the own-minus-swap gap not wider | design section 5: model beats walk by >= 5 on its own trajectories, own rule >= 33/84, closed-loop AUROC >= 0.80; kill: own rule <= 27, too-early >= 16, oracle <= 50 |
| 2 | **(b) STOP supervision on goal states seen from every heading.** Built: X3 (DART; read out 06:10 ET, FAIL) and X4 (v5 + DART, reserved to the user). Relabelling the v5 shards adds nothing: the collector stored `geodesic_m` and the shards already label STOP by geodesic distance <= 1 m. A targeted collection would replay each of the 150 episodes' step-1250 on-policy trajectory (actions stored in the v5 shards; no weights on Trinity) to its closest approach, drive the shortest-path follower to the goal, and spin 24 x 15 deg there and at three points 1.5-2.5 m away, through the training frame pipeline: about 150 x 250 = 37,500 states, about 10 min on the trinity-2-28 CPU collector, under 1 GB | step-1250 head on its own states fails only when it arrived by a detour and faces away (0.18 vs 0.82-0.86); demonstrations: one heading per goal, always on-route; X3 raised near-goal firing (0.16 -> 0.44) | X3/X4 built; the collection needs a replay-then-follow-then-spin mode in the collector plus set B in the trainer (v6comb2 tree), then ~4 GPU-h | X3's read-out, already run: 15/84 vs walk 27, AUROC 0.678. DART's STOP labels sit late (step 112 vs 74), so X3 learned "late means stop"; a new collection must place STOP labels without a progress correlation (the replay design above labels the policy's own arrivals) | as rank 1 |
| 3 | **(c) The STOP target radius matched to success (1 m -> 2 m)**, demonstrations by remaining path, on-policy by stored geodesic distance | 10 of X2's 15 late/never failures pass the goal at 1-3 m; 6 of them pass goals X2 recognises on ground truth; X3 has 8 such late stops | a flag plus relabelling from stored distances; ~4 GPU-h | X7's or X3's trace: if late/never failures with closest approach 1-3 m stay >= 8, the radius binds | late/never with closest approach 1-3 m <= 3 and model beats walk by >= 5 |
Rejected as a next arm: changing what the head reads (the instruction-after-frames read-out or a current-view-only head).
The head already reads the instruction, and removing the long-range history drops ground-truth AUROC to 0.62.

**What X3's read-out adds (rule stated at 05:16 ET, result read at 06:10 ET).** The rule: if X3 meets the stop bars
(model beats walk by >= 5, AUROC >= 0.80), goal views from every heading fix stopping and X4 unchanged runs before X7;
if X3 misses them, X7 ranks first. **X3 misses every stop bar** (model 15 vs walk 27, AUROC 0.678), so X7 ranks first,
and **X4 unchanged is not the next arm for stopping**: half of its on-policy share is DART, whose STOP labels are
frequent (29% of its states: about 18% of X3's batch items are STOP-positive against X2's 4%) and late (step 112 against
74), and X3 over-fires both ways: early (16 stops, at a median 4.5 m walked, three within the first two steps) and more
the longer it walks. (X4 may still help reaching; that is not what is broken here.) X7 shifts the positive share far
less (about 6%; section 7, finding 3) and its labels lean the other way: its
STOP-1 items (K1) sit early in their episodes (walked median 3.0 m, 40% along the route) and its STOP-0 items late (K2:
8.5 m, at the route end), so they push against the progress cue that X3 amplified. X3's 13 late stops include 8 that
never come within 1 m, so the radius (rank 3) binds there too.

## 4. X7: design, code, checks
**Design** fixed 2026-12-02 05:16 ET, before any X7 code existed or ran: `stage/nav_x7/x7_design.txt` (sha256
`733a9e47...`). It rests on the diagnosis above (X2's read-out, the v5 and step-1250 probes on `train_cal_dev`); no X3,
X5 or X6 result existed or was opened, and it was not revised afterwards.
- **Base tree:** X6's `nav_e2e_code_v6cf.tar.zst` (sha256 `55c6aa6b...`; extracted tree equals X6's staged tree). It
  holds the virtual-index pair machinery and the pair schedule, so the change is smaller there than on v6dec (no pair
  machinery) or v6comb2. X6's feature stays off; X6 and X7 pairs refuse to run together.
- **Table** (`stage/nav_x7/make_stop_pair_table.py` -> `navx_stop_pair_table_train10pct.json`, sha256 `b416c8fb...`;
  log `logs/nav_x7/tests/make_stop_pair_table_run1.log`). From training files only (R2R-CE train reference paths +
  stored ground-truth poses/actions); the 5 held-out scenes dropped. 1,036 candidate (A, B) pairs in the 998 training
  episodes; 460 rejected because the two goals lie < 3.5 m apart; **576 matches**, 211 distinct goal nodes (308 A episodes), 316 B
  episodes, 49 scenes. Frames: K1 4,500, K2 2,981, K3 14,669. The frame rule is one function
  (`nav_dataset.stop_pair_frames`) used by the builder and re-run by the trainer on every match at start.
- **Labels.** K1: an upper bound on the geodesic distance to A's goal (along B's walked path to its closest approach to
  the node, plus the hop to A's end) <= 1 m, and B's own STOP target 0. K2: A's own demonstration STOP frames whose
  straight-line distance to B's end is >= 3.5 m (geodesic >= 3.5 m, so stopping there fails B: B's end lies within 0.5 m
  of B's goal, leaving >= 3.0 m). K3: B's frames >= 3.5 m from A's end. A's end and B's closest approach lie within 0.5 m
  of the shared node. Verified afterwards with navmesh geodesics on all 49 scenes (section 7): every K1 frame lies
  within 0.999 m of A's end (1.25 m of A's goal); every K2 frame >= 3.82 m and every K3 frame >= 3.05 m from the goal of
  the instruction it is shown with.
- **Share:** every 8th micro-batch per rank (rank-staggered), its 2 demonstration slots replaced by one swapped item + its
  twin: 2 pairs per optimizer step, 1/16 + 1/16 of the 32 demonstration slots; kinds K1, K2, K1, K3 by (rank + n) mod 4.
  In 300 steps: **300 K1, 150 K2, 150 K3 swapped items + 600 twins**. Window by X2's rule from the pair stream, shared.
- **Equal to X2:** 300 steps from step 1250 (`7bf83fe6...`), v5 shards s0-s2 at 0.5 (with their three DONE pins, as X6),
  KEYFRAME_WEIGHT 4, HISTORY_WINDOW_MAX 60, HISTORY_WINDOW_PROB 0.5, seed 17, warmup 15, 4 GPUs. Recipe-matched, not
  bitwise: the dataset's window stream shifts after a replaced slot, as in X6.
- **Code** (`stage/nav_x7/code_v7sp/`; diff `stage/nav_x7/x7_code_v1.diff`): `nav_dataset.py` +227 (frame rule, table
  loader that binds the table to the loaded training demonstrations and re-derives every list, pair items at virtual
  indices), `train_nav_vla.py` +90 -3 (`--sp-table-json`, `--sp-pair-every`, the schedule in `OnPolicyMixStepSampler`,
  per-kind counts in step logs and `run_summary`), `orchard_train_nav_vla.sh` +16 (`SP_PAIR_EVERY`, `SP_TABLE_SHA256`
  pin, exit 4 on a wrong pin). The move loss masks a swapped item through its weight 0 in the existing weighted mean; the
  STOP loss is X2's plain smoothed BCE (no mask needed).

**Checks (all pass).**
- Real data, trinity-2-18 (`stage/nav_x7/tests/test_x7_local.py`, log `logs/nav_x7/tests/test_x7_local_run4.log`): the
  builder's source equals the 150 local episode files bitwise; the 7 local matches re-derive from the npz files; an
  independent re-implementation reproduces all 576 matches (35 differ only at frames within 1e-6 m of a threshold:
  summation order); 511 named episodes, all training scenes, none held out, none in an evaluation scene. Items: the
  swapped item carries the other instruction, the frames' own history (= its twin's), STOP 1/0/0 re-checked from the poses,
  move weight 0, distance and subgoal masked; the twin equals the frames' own demonstration item in every target and the
  move weight (and the history at window 0); 928 swapped items and 928 twins checked over windows 0/1/3/60. Sampler,
  4 ranks x 302 steps, on the local table and on a stub with the full table's groups: exactly 2 pairs per step, kinds follow
  the cycle, 300/150/150 in 300 steps, replaced slots were demonstration slots, every other slot equals X2's draw, 2
  on-policy slots per micro-batch. Feature off: 2,804 items, the sampler draws and a collated batch equal the base tree's;
  with the table on, regular items still equal it. Refusals: a held-out `train_cal_dev` episode as A or as B present in
  the shard dir, an unknown id, the full table against a 150-episode run, an extra or missing frame, a node moved 0.6 m,
  t* off by one, an altered instruction, a wrong schema, another radius, a run without the soft-STOP radius, other
  thresholds, a self-match, a duplicated match, a wrong `episodes_named`, a cross-scene match, X6 and X7 together.
- Launcher block run verbatim (`stage/nav_x7/tests/test_x7_launcher_block.sh`, log `..._run1.log`): the X7 configuration
  adds exactly the two flags; defaults add none; wrong pin (exit 4), missing pin, no on-policy mix, pin without pairs, a
  non-integer schedule, X6 and X7 together: refused.
- Tiny-model trainer, trinity-2-28, p1cpu, FSDP2 on 2 CPU ranks (`stage/nav_x7/tests/test_x7_cli.py`, log
  `logs/nav_x7/tests/test_x7_cli_run1.log`): a 2-step run with pairs completes and exports; rank 0 logs one K1 pair in
  step 1 and none in step 2; losses finite; `run_summary` records the table sha256, schedule and counts; the X2 form is
  unchanged; the full table, pairs without a table, and X6 + X7 pairs are refused.

**Tar, job.** `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_x7/code/nav_e2e_code_v7sp.tar.zst`, sha256
`5414ad716cd373a8d986eda6bf45fd5e699d5461c83e2e70a39a0aed4fcd2611` (new prefix; the GCS copy was re-downloaded and is
identical; the tar equals the staged tree). Scripts `logs/nav_explore/bA_v7sp/{env.sh,dry.sh,submit.sh}` from
`stage/nav_x7/make_x7_job.sh`. Dry run `stage/nav_x7/dry_x7.sh` PASS 05:32:09 ET (`dry_check_x7.txt`; last
`--time=02:20:00`, `--hold`, 4 GPUs on advanced, the env checks). Limit: 300 x 12 s = 60 min + about 15 min staging,
validation and export (X2: 56:31 elapsed for 43:51 of steps) + under 5 min table check + 60 min spare = 2:20:00.
RUN_ID `nav_e2e_N0_v7sp_kf4_win60_sp8_s17_k300` (output prefix empty before submission). Before submitting: 10 of our
jobs on `advanced` (bar: 11). Submitted once: `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' <
logs/nav_explore/bA_v7sp/submit.sh` -> **179133**, `PENDING JobHeldUser`.

## 5. Reading X7 when it lands
1. Traces: `TRACES_SUBMITTED x7 ...` lines appear in `logs/nav_x7/status.txt`; when
   `logs/nav_v5_trace/x7_trace_watch_status.txt` says `all three terminal; all COMPLETED=1`, run
   `bash stage/nav_x7/fetch_results_x7.sh nav_x7t_p0_gen nav_x7t_p1_gen nav_x7t_p2_gen`. On an infrastructure failure
   resubmit once with `bash stage/nav_x7/go_x7.sh nav_x7t_p<k>_gen submit` and restart
   `setsid nohup bash stage/nav_x7/watch_x7_trace.sh x7 > logs/nav_x7/watch_x7_trace.nohup2.log 2>&1 < /dev/null &`. On a
   parity failure, stop.
2. Against X2: `/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -I -B stage/nav_v5_trace/readout_x23.py --trace
   logs/nav_v5_trace/results/nav_x7t_p{0,1,2}_gen --reference logs/nav_v5_trace/results/nav_x2t_p{0,1,2}_gen/episodes.jsonl
   --ref-label x2 --json logs/nav_x7/readout_x7_vs_x2.json | tee logs/nav_x7/readout_x7_vs_x2.txt`; then the failure
   taxonomy (`stage/nav_v5_trace/fail_taxonomy.py`) and the ceiling table with X7 added to `ARMS` in a copy of
   `stage/nav_x7/stop_ceiling.py`. Judge by design section 5 plus the threshold-free tests of
   `stage/nav_x7/x7_reading_rule_addendum.txt` (06:37 ET, after the cross-check; the arm unchanged): the nested
   leave-one-scene-out rule on X7's trajectories >= 39/84 and >= 5 over X7's walk rule, and place separation inside the
   8-12 m and 12-16 m walked bands up >= 0.05 over X2's 0.693 / 0.617.
3. Probe: `PROBE_RESULT x7 ...` arrives in `logs/nav_x7/status.txt` by itself; the read-out
   `logs/nav_x7/probe_readout_x7.txt`. Recompute ground-truth recognition with `stage/nav_x7/stop_cause.py` after adding
   `x7` to its `PROBES`.

## 6. Detached processes (setsid nohup; none releases, cancels or changes a job; none deletes)
| pid | script | status | ends when |
|---|---|---|---|
| 3936681 | `stage/nav_x7/watch_x7.sh 179133` (copy of X6's watch) | `logs/nav_x7/x7_watch_status.txt`; `JOB_RUNNING x7`, completion or failure events, then the exit event, in `logs/nav_x7/status.txt` | the job ends, 4 ssh failures in a row, or 40 h pending |
| 3987128 | `stage/nav_x7/submit_queue_x7b.sh` (replaces `submit_queue_x7.sh`, pid 3936683, stopped with `kill` at 06:13 ET) | `logs/nav_x7/submit_queue_x7b_status.txt`; `TRACES_SUBMITTED x7` lines | waits for an event line `<date> <time> EST TRAIN_COMPLETE x7` or finds the GCS marker itself (every 10 min), confirms the marker, then submits the three traces `nav_x7t_p{0,1,2}_gen` (gated by `go_x7.sh` on the marker, steps 300 and the bundle files; fewer than 5 of our `general` jobs) and starts `stage/nav_x7/watch_x7_trace.sh`; exits without submitting only if job 179133 has ended (sacct, one ssh per 30 min) and no marker appears within 30 min |
| 3987130 | `stage/nav_x7/probe_queue_x7b.sh` (replaces `probe_queue_x7.sh`, pid 3936685) | `logs/nav_x7/probe_queue_x7b_status.txt`; `PROBES_ARMED x7` | same wait; then reads `bundle_sha256` from X7's `run_summary.json` for up to 2 h after the marker and submits probe `x7` through `stage/nav_x4/probe/` |
| 3987132 | `stage/nav_x7/finish_probes_x7b.sh` (replaces `finish_probes_x7.sh`, pid 3936687) | `logs/nav_x7/finish_probes_x7b.log`; one `PROBE_RESULT x7 ...` line (against s1250, t300, and x2/x5/x6 when fetched) | the probe watch's exit event, the queue's give-up event, or 12 h after the probe's submission; no cap before that |
| (ended) | `stage/nav_x7/codex_read/run_x7_codex_v2_at0620.sh` (pid 3924763) | `stage/nav_x7/codex_read/started.txt`, `final_x7_v2.md` | ended 06:33 ET, rc 0 |
Trace jobs are built in `logs/nav_v5_trace/nav_x7t_p{0,1,2}_gen/` (v5t2 evaluator, 200 steps, STOP suppressed, slices
0:28/28:56/56:84, 1 GPU, 58 min; output `gs://.../eval/diag_N0_x7_caldev_trace/`, empty); a gated-demo dry run of p0
(gated on X2's finished run) passed at 05:33:53 ET.

## 7. Cross-check (Codex gpt-6.2-astra, high effort, read-only, under lanemsg `spatial_v2_v11/nav_x7_codex`)
The first call hit the Codex usage limit at 05:23 ET; the same prompt ran 06:20-06:33 ET on the code as submitted
(`stage/nav_x7/codex_read/prompt_x7_v2.md`, diff `x7_code_at_launch.diff`, output `final_x7_v2.md`, transcript
`transcript_x7_v2.log`). **Verdict FIX-FIRST.** No finding shows a wrong label, a leak or a bug in the run, so **job
179133 stays as submitted** (no cancel, no resubmission). Findings and answers:
1. **MAJOR: the K1 hop is a straight line, unchecked against walls.** Checked with navmesh geodesics (Habitat 0.2.4 on the
   49 training-scene navmeshes, trinity-2-28 CPU; `stage/nav_x7/x7_geodesic_check.py`, `logs/nav_x7/x7_geodesic_check_run1.log`,
   per-frame distances `logs/nav_x7/x7_geodesic_out.json`): all 4,500 K1 frames lie within 0.999 m geodesic of A's
   ground-truth end (the point the STOP rule measures to) and within 1.25 m of A's benchmark goal. No K1 label is wrong.
2. **MAJOR: K2/K3 bounds use the episodes' end poses, not the benchmark goals.** Checked against the goals themselves:
   the goal equals the reference-path end in all 1,152 episode ends (`logs/nav_x7/x7_label_goal_check.txt`); geodesic
   distance from every K2 frame to B's goal is >= 3.82 m and from every K3 frame to A's goal >= 3.05 m (straight line >=
   3.40 m and 3.04 m), so stopping there fails the instruction's episode (success needs < 3 m). No negative label is wrong.
   The node match by 0.1 m keys and the unchecked `b_node_index` do not enter any label (labels depend on poses only).
3. **MAJOR: X7 raises the share of STOP-positive items (about 450 in the 1,200 replaced slots, against about 75), so a
   logit shift could raise success at the fixed 0.5 threshold without better grounding.** Agreed as an attribution
   caveat (batch positives about 6.2% against X2's 4.1%). The arm is unchanged; the read-out adds threshold-free tests
   that a uniform shift cannot pass: the nested leave-one-scene-out rule on X7's own trajectories (thresholds re-fit per
   scene) must beat X2's 36/84 and X7's own walk rule by >= 5, and place separation inside walked bands (closed loop and
   ground truth) must rise over X2's. A positive-frequency-matched control is the follow-up if X7 passes.
4. **MAJOR: the evidence does not separate viewpoint from grounding; the heading effect sits only in the detoured,
   off-heading cell.** Agreed, and the cause now says so (section 1, finding 2: route or final view suffices, the place
   alone does not; 0.18 only when both are off). X2's own probe now supplies the recognition counts (49/84; 11/84 with
   another scene's instruction). Codex's falsifier, kept as the decisive probe for a later arm: at fixed near-goal poses
   and a fixed instruction, rotate only the final view, then change only the history; if STOP survives the rotation and
   dies with the history, the history (route) dominates.
5. **MAJOR: the 13.6 m early-stop detour was measured after the STOP.** Correct; fixed. At the STOP step X2's 8 early
   stops have walked a median 5.9 m (0.66 of the shortest path), 8.7 m from the goal, 6 of 8 more than 2 m off the route
   (`logs/nav_x7/early_stops_at_stop_step.txt`); the progress cue explains the late stops (14.6 m, 1.63 x), not these.
   The radius finding stays a plausibility, not a recovery estimate.
6. **NOTE: the calibration replay is causal and 36/84 is the honest number;** "distinct goal nodes" counted A
   episodes. Fixed: 211 goal nodes (308 A episodes).
7. **MAJOR: a progress-and-text shortcut survives the twins** (infer expected progress from the instruction, compare it
   with apparent progress). The twins rule out frame-only and instruction-only rules, and K1 against K3 gives the same
   instruction both labels. An expected-progress rule fails K1 itself: K1 frames sit at a median 3.0 m walked, well short
   of A's route, and K3 includes frames near A's route length. What survives, measured here
   (`logs/nav_x7/x7_progress_shortcut_check.txt`), is "foreign instruction and early in the frames' own route -> STOP"
   (0.90 of swapped items). It needs a foreign-instruction detector, which never fires in closed loop where the
   instruction always matches the start; if detours read as foreign, it shows as early stops (kill bar >= 16) and in the
   probe. The cross-scene probe cannot see an expected-progress rule; the closed-loop early-stop count can.
8-11. **NOTES:** no held-out or unseen data path (agreed); the schedule, encoding and twins are as stated (agreed);
   replaced demonstration slots can be wall-recovery draws, and the window stream shifts (recipe-matched, not bitwise,
   as stated); swapped items still move shared weights through the STOP loss (intended), and training accuracy logs
   count their source action (cosmetic; held-out scoring unaffected); a stale `SP_TABLE_SHA256` aborts a feature-off
   launch (by design).

## 8. X3 and X2-probe read-outs consulted
- **X3** (traces 179047, 179070, 179079, all parity checks passed, 0 blank endings; fetched by
  `stage/nav_x7/fetch_x3_for_x7.sh` into `logs/nav_x7/x3_results/`; read-out with the unchanged
  `stage/nav_v5_trace/readout_x23.py` against X2: `logs/nav_x7/readout_x3_vs_x2.{txt,json}`; ceiling
  `logs/nav_x7/stop_ceiling_x3.txt`). Own rule 15/84, walk rule 27/84, AUROC 0.678, Spearman(predicted remaining,
  goal distance) 0.080, median STOP distance 8.74 m, blocked share 0.283, oracle 44/84: verdict FAIL (AUROC < 0.70).
  Against X2: 4 wins, 19 losses, -15 episodes [-24, -6]. Failures: 16 too early (9 after detours), 13 too late, 0 never.
  Honest stop rules on X3's paths: nested LOSO 32/84 (+5 over its own walk rule, below X2's 36). Read as evidence in
  section 1 and in "What X3's read-out adds" (section 3).
- **X2's probe** (job 179103, `PROBE_RESULT x2` at 06:27 ET in `logs/nav_x4/status.txt`; rows in
  `logs/nav_x4/probe_results/x2/`; this lane's tables `logs/nav_x7/stop_cause_x3_x2probe.txt`): near-1 m AUROC own 0.916,
  another scene's 0.790; recognition 49/84 own, 11/84 swapped; place separation inside walked bands 0.85 / 0.80 / 0.90 own
  against 0.69 / 0.64 / 0.61 swapped; stop logit change near the goal 1.27. Used in section 1.

## 9. Not determined
- The viewpoint effect on X2's own head: X2's traces store no pose; it is measured on the step-1250 head.
- Whether K1 views (other routes through a goal) are recognisable from the frame at all when they face away from the
  landmark the instruction names; the label is right by position, the frames may not show it. Three local matches,
  `logs/nav_x7/x7_k1_examples.png` (per row: A's final frame, B's frame at A's goal, a K3 frame of B): two of the three
  B views face 165 deg away from A's final view and show the corridor B arrived through.
- Whether 600 pairs in 300 steps are enough dose; X6 uses the same share.
- A residual shortcut among the swapped items (`logs/nav_x7/x7_progress_shortcut_check.txt`): "STOP iff the frame lies
  in the first 70% of its own episode" fits 0.90 of them (weighted as drawn; distance walked alone 0.81), because K1
  frames sit early in B's route and K2 frames at A's end (K3: 4,741 frames before B reaches A's goal, 9,928 after). The
  twins block it on pairs (the same frames carry 0 under their own instruction), so using it needs a detector of the
  swapped instruction, for example a history whose start does not match the instruction's start. In closed loop the
  instruction always matches the start, so at worst this makes the pairs useless; if the head reads a detour as a
  mismatch, it shows as more early stops (kill bar: too-early >= 16) and as p_stop rising far from the goal under another
  scene's instruction in X7's probe (the design's shortcut check).
