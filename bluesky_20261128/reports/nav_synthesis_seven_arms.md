# Navigation synthesis after seven closed-loop arms, and the next single change

Lane `spatial_v2_v11/nav_x7_readout`, trinity-2-18, 2026-12-02 15:16 EST. This report completes section 4 of
`reports/nav_replan_after_six_arms.md`, which waited for X7's closed-loop read-out, and leaves that report unchanged.
Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Every number comes from the 84
held-out training-scene episodes (`train_cal_dev`); no unseen-environment data was read. **Each arm is one seed on 84
episodes.** X2's second seed, X2b (job `179458`, queued for tonight), is the first noise-floor measurement. Until it
lands, a paired gap is "beyond the seed gap" only against the re-plan's bounds: a lower bound of 9 own, 8 walk and 9
oracle, and an upper bound of 18, 10 and 16.

**Design only: nothing in this report was built or submitted.**

## Decision
- **Next arm:** X8 = X2 plus **on-policy states within 2 m geodesic of the goal labelled STOP**. Demonstrations keep the
  1 m remaining-path label.
- **Base:** X2's base, or FS1 if FS1's verdict tonight is PASS or REACH.
- **Why this change:** the re-plan fixed the order in advance: "change 1 first if X7 does not fix stopping". X7 does not
  fix stopping: it meets 0 of 4 stop bars and its own kill rule (`reports/receipt_nav_x7_readout.md`).
- **The failure it targets is unchanged in X7.** In both X2 and X7, 10 late or never-stopping failures pass the goal at
  1-3 m without entering the 1 m label radius. X7's own head recognises 9 of those 10 goals on ground-truth frames.
- **What waits:** change 2 (own-move labels for other-scene-instruction items) waits for FS1.

## Seven-arm table
Every arm except step 1250 is 300 steps from step 1250, traced on 84 `train_cal_dev` episodes with STOP suppressed for
200 steps. Column notes:
- "own / walk / oracle": the model's own stop rule (first p_stop >= 0.5) / the no-model rule (stop at 8.76 m walked) on
  the arm's own paths / any step within 3 m.
- "never": failures that never come within 3 m.
- "late at 1-3 m": late or never-stopping failures whose closest approach lies at 1-3 m.
- "branch gap": P(own branch | own instruction) − P(own branch | another scene's instruction) at the probe's 46
  decision-point instances.
- Differences against X2 are paired, with 95% bootstrap intervals in episodes.

| arm | adds | own / walk / oracle | never | late at 1-3 m | stop AUROC | branch gap | own and oracle vs X2 | what it showed | combined recipe |
|---|---|---|---|---|---|---|---|---|---|
| step 1250 | base (10% demonstrations, 1.35 epochs) | 18 / 18 / 37 | 47 | - | 0.697 | 0.11 | −12 [−22, −2]; −16 [−26, −6] | the STOP head ties an odometer; 53% of forwards blocked | - |
| v5 | on-policy states (150 episodes) | 25 / 25 / 57 | 27 | - | 0.749 | 0.15 | −5 [−15, +5]; +4 [−5, +13] | on-policy states fix being stuck (blocked 53% -> 25%); stopping still equals the walk rule | keep |
| X2 | v5 + history window + keyframe weight | 30 / 33 / 53 | 31 | 10 | 0.735 | 0.13 | - | the window and keyframe weight loosen the distance-walked tie and halve early stops (17 -> 8); the STOP rule still trails the walk rule | keep (base) |
| X3 | X2's changes on DART recovery data, no on-policy | 15 / 27 / 44 | 40 | - | 0.678 | 0.13 | −15 [−24, −6]; −9 [−17, −1] | STOP labels placed late teach "late means stop"; reaching falls back | drop DART as STOP supervision |
| X5 | X2 + move weight 8 on decision frames | 21 / 28 / 45 | 39 | - | 0.732 | 0.17 | −9 [−17, −1]; −8 [−16, 0] | weighting does not make the move head read the instruction; killed by its own rule | drop |
| X6 | X2 + counterfactual-instruction move labels | 24 / 25 / 51 | 33 | - | 0.687 | 0.04 | −6 [−16, +4]; −2 [−12, +8] | it learned "mismatch means turn", not the route | drop as built |
| **X7** | X2 + instruction-conditional STOP pairs | **20 / 23 / 45** | **39** | **10** (9 recognised) | **0.746** | **0.13** | **−10 [−19, −2]; −8 [−17, +1]** | the STOP head reads the instruction more (near-goal own-minus-swap AUROC gap 0.126 -> 0.197) but stops at the place no better: ground-truth recognition 49 -> 52, honest stop rule 21/84 (X2 36), late stops 10 -> 18; killed by its own rule (own <= 27, oracle <= 50) | drop as built |

## What the seven arms support
- **On-policy states are still the one lever that moved reaching.** That evidence comes from v5 and X2 against step 1250,
  and from X3 against X2 run backwards.
- **No label or weight change after X2 helped.** Five changes on the same small data (X3, X5, X6, X7, plus the DART
  data): each left the STOP rule at or below its walk rule, and none raised oracle success above X2's 53.
- **X7 is the first stop-targeted change whose own-rule loss against X2 is beyond the lower bound of the seed gap.** The
  loss is −10 with its interval below 0. It is still inside the upper bound of 18.
- **Two failures remain, of about equal size in X2:**
  - not reaching: 31 never within 3 m;
  - stop timing among reached goals: 23 failures, 15 of them late or never.
- **X7's lesson for the second failure.** A head that reads the instruction more still does not fire at the place.
  - On first arrival, p_stop fell from 0.495 to 0.341.
  - The goals it passes at 1-3 m are mostly ones it recognises on ground truth: 9 of 10, against X2's 6 of 10.
  - So the 1 m label radius, not recognition, binds those 10. By the X7 design lane's rank-3 test, 8 or more such
    failures means the radius binds; X7 has 10.
- **A higher STOP-positive share did not over-fire X7.** X7 raised the share of STOP positives in a batch from about 4.1%
  to 6.2%, yet:
  - its too-early stops stayed at 7 (X2: 8);
  - its firing more than 5 m from the goal stayed at X2's level in every walked band.
  - This is the first evidence that a share near X8's projected 7.6% need not repeat X3's over-firing. X3 reached about
    18%, with labels placed late in the episode.

**A combined recipe:**
- **Keeps:**
  - on-policy states (v5 shards at 0.5);
  - the history window (60, p 0.5) and keyframe weight 4;
  - the corrected frames.
- **Drops:**
  - DART recovery data as STOP supervision;
  - decision-frame move weighting;
  - counterfactual-instruction move labels as built;
  - instruction-conditional STOP pairs as built.
- **Still open:**
  - the demonstration pool (FS1);
  - the STOP label radius (X8).

## The next single change: X8, a 2 m STOP radius on the policy's own states
**What changes.** On-policy states whose stored `geodesic_m` is at most 2.0 m become STOP targets; everything else equals
X2. Demonstrations keep the 1 m remaining-path label, so the end-of-route view cue is not widened further.
- **Code.** It is a relabel, because the v5 shards already store `geodesic_m` per state. The change is one flag and a
  pinned value in X2's code tar (`nav_e2e_code_v6_histfix`), applied where the on-policy STOP target is read.
- **Counts on the shards** (re-plan section 4):
  - 2,001 states within 2 m (8.9%, 56 of 150 episodes), against 452 within 1 m.
  - The batch STOP-positive share rises from about 4.1% to about 7.6%.
- **Cost:** about 6.6 GPU-h with traces and probe. That is about 70 min on 4 H100 (X2 ran 56:31), plus three 1-GPU traces
  of about 28 min each, plus the probe.

**Why the 2 m radius and not 1.5 m first.**
- The passes the label covers directly, by closest approach (`logs/nav_x7/late_pass_1to3m_recognised_x7.txt`):

| label radius | X2's 10 passes covered | X7's 10 passes covered | on-policy states labelled STOP | batch STOP-positive share |
|---|---|---|---|---|
| 1.5 m | 1 | 1 | 1,157 (5.2%) | about 5.7% |
| 2 m | 4 | 3 | 2,001 (8.9%) | about 7.6% |
| 3 m | 10 | 10 | 3,211 (14.3%) | about 10% (extrapolated) |

- 1.5 m covers almost none of the passes.
- 3 m covers all of them, but its share moves halfway to X3's 18%, and its label edge coincides with the success radius.
- 2 m is the order's stated change. The remaining passes lie at 2.0-2.8 m, and only an outward spread of the learned
  firing would catch them.
- X7 showed that a 6.2% positive share did not raise early or far firing.
- **Fallbacks:** the 1.5 m variant if X8 over-fires; 3 m if X8 is clean (no over-firing) but the 2-3 m passes remain.

**Base.**
- **Default: X2's base.** Step-1250 init, 10% demonstration pool, v5 on-policy shards at 0.5, keyframe 4, window 60 / 0.5,
  seed 17, 300 steps, 4 GPUs.
- **Switch to FS1's base** if the `FS1_READOUT` line in `logs/nav_replan/status.txt` reads PASS or REACH tonight. FS1's
  criteria (`stage/nav_replan/fs/fs_recipe_v2.txt`) say: on REACH, "the next stop-label change is stacked on FS1"; on PASS,
  the full split becomes the base pool.
- **Stay on X2's base** on KILL, NULL or INCONCLUSIVE, or if FS1 has not read out by the time X8 is built.
- **Status at 15:16 EST:** FS1 is built and dry-checked (`FULLSPLIT_RECIPE` 14:41 EST), and no `FS1_READOUT` line exists.

**Success and kill on X2's base** (fixed here, before X8 exists; same 84 episodes, same evaluator):
- **SUCCESS requires all five:**
  1. The own rule beats the walk rule on X8's own paths by at least 5.
  2. Own-rule success reaches at least 33 of 84 (X2 + 3).
  3. Closed-loop stop AUROC (p_stop against goal < 1 m) reaches at least 0.80.
  4. At most 3 late or never-stopping failures have their closest approach at 1-3 m (X2: 10; X7: 10). This is the test
     specific to the radius.
  5. The nested leave-one-scene-out stop rule on X8's paths reaches at least 39 of 84 and beats X8's walk rule by at least
     5. This is the threshold-free test of the X7 addendum, needed because the positive share rises.
- **Beyond the seed gap:** additionally, own minus X2 must be at least MRD_own (from X2b), with its paired interval above
  0. At the re-plan's lower bound of 9 this means own >= 39.
- **KILL if any one holds:**
  1. Own-rule success <= 27.
  2. Too-early stops >= 16 (twice X2's 8). Then run the 1.5 m variant before dropping the radius idea.
  3. Oracle success <= 50 (X2 − 3).
- **Otherwise inconclusive.** The late-at-1-3 m count and the far-from-goal firing rates by walked band decide whether to
  try 1.5 m or 3 m.
- **Also reported, without bars:** the stop AUROC against goal < 2 m and < 3 m. A 2 m label is expected to raise p_stop at
  1-2 m, which the < 1 m AUROC scores as false positives.

**Success and kill on FS1's base.** The same five success tests and the early-stop kill apply, with FS1's numbers in
X2's place:
- success needs own >= FS1's own + 3;
- kill if own <= FS1's own − 3, oracle <= FS1's oracle − 3, or too-early >= max(16, 2 x FS1's).

**Prediction, written before any run:**
- Late or never failures at 1-3 m fall from 10 to about 6, so test 4 (at most 3) is likely to fail at 2 m. This lane
  keeps the bar the X7 design lane stated for the radius, rather than lowering it after seeing these counts.
- Own-rule success rises by 2-5 over X2. The label reaches 4 of X2's 10 passes, 2 of whose goals X2 recognises on ground
  truth, and some firing spreads outward to 2-3 m.
- Oracle success is unchanged, because the change touches STOP labels only.
- The prediction is that X8 lands inconclusive or partly successful. Even so, it is the cheapest direct test of whether
  the label radius, rather than recognition, limits stopping. A clean X8 with passes left at 2-3 m sends the next arm
  to 3 m.

**Why change 2 waits.** Change 2 (other-scene-instruction items labelled with the episode's own move) targets the move
head's instruction reading. Neither X6 nor X7 moved it: X7's branch gap is X2's 0.130. FS1 more than doubles the
same-edge decision points (13.7% to 29.8% of path nodes), which change 2 would train on. Its read-out bar is the probe: the
matched partner must move the policy at least 0.10 more than an unrelated instruction, and the branch gap must reach 0.20.

## Risks
- **Noise.** One seed per arm. If X2b shows a seed gap near the upper bound (18 own), X8 needs a second seed before a gain
  of under 18 is read as real.
- **Over-firing.** More positives fire the head more (X3's lesson). The early-stop kill (>= 16) and the far-firing table
  guard it; 1.5 m is the frequency-matched fallback.
- **Off-route labels.** On-policy states within 2 m include states that face away from the goal or arrive by a detour.
  X8 labels them STOP, which the view-or-route cause says the head cannot recognise. They may teach "near and anything
  goes" or add noise. The late-at-1-3 m test and recognition on ground truth would show either.
- **Unequal coverage.** 56 of 150 on-policy episodes hold a state within 2 m, against 45 within 1 m. The new positives
  come from 11 more episodes and more states per episode, not from every route.

## Files
- This report; its source read-out is `reports/receipt_nav_x7_readout.md`.
- The six-arm section it completes: `reports/nav_replan_after_six_arms.md`, section 4 (not edited).
- Evidence: `logs/nav_x7/late_pass_1to3m_recognised_x7.txt`, `logs/nav_x7/x7_recognition_and_stops.txt`,
  `logs/nav_x7/stop_cause_x7.txt`, `logs/nav_v5_trace/fail_taxonomy_x7.txt`.
- Copy: `/data2/jjyeung/agent_project_data/distill_design/NAV_SYNTHESIS_20261202.md`.
