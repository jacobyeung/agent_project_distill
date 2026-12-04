# Navigation arm for protocol P1: NOP (X2's recipe without its on-policy half), its reading rule and its build

Lane `spatial_v2_v11/nav_next_arm_p1`, trinity-2-18, 2026-12-03 from 22:59 EST. Relative paths resolve under
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Events: `logs/nav_next/status.txt`.
Numbers come from aggregate statistics the records already print (84 `train_cal_dev` episodes, run summaries, sacct); no
evaluation-split file was read. Nothing was submitted (dry modes and `sbatch --test-only` only); no job was touched.

## Question
Which one arm is most likely to show a difference P1 (3 arm runs vs the 4-run X2 reference, one pooled t-test) can
detect, ready when the 4-GPU block frees at about 17:50 EST on 12-04?

## Answer
- **No ranked improvement candidate has evidence for an effect P1 detects with 80% power.** The brief's 9.7 is the
  model's no-shift figure for the full-trace oracle (10.9 for osr_exec, P1's reach measure). The reference runs show more
  spread; no seed-20 total gives a four-run SD below 5.74, so P1 detects about 15-19 of 84 on osr_exec, 21-26 on own.
- **Arm: NOP, X2's recipe without its on-policy half.** Removing it has measured anchors of that size. It is the
  best-motivated ablation ready to run (not a validated positive control), and it isolates the line's only supported
  lever. Planning assumption: D on osr_exec of -10 to -17 (central -13). Power at -13 is 0.50-0.67 at the measured spread
  and 0.92 in the model (estimates).
- **Runner-up: DAG2, a second on-policy round:** planning assumption +3 to +9 (central +6), power 0.15-0.20; it needs a
  collection first, so it cannot start at 17:50 EST.

## 1. What P1 can detect now (`stage/nav_next/power_measured.py` -> `logs/nav_next/power_measured.txt`)
Monte Carlo of P1's test (pooled t, df 5) on normal run totals from `logs/nav_noise_launch/readout_s19.json`: plug-in
scenarios (the four-run figure is a sample-SD floor seed 20 can raise; powers are reach-test powers, not adoption odds).

| measure | reference runs | 80% detectable size, 3 vs 4: model SD / four-run minimum / three-run SD | 6 vs 6 / 8 vs 8 at the 3-run SD |
|---|---|---|---|
| osr_exec (reach role) | 45 / 39 / 53, SD 7.02 | 10.9 (SD 4.04) / 15.4 (5.74) / 18.9 (7.02) | 12.6 / 10.6 |
| own rule (stop role, adoption) | 30 / 18 / 37, SD 9.61 | 12.6 (4.67) / 21.1 (7.85) / 25.9 (9.61) | 17.3 / 14.4 |

Covariance is 0.71 of osr_exec's run-to-run variance (SD² 49.3 = 14.3 per-episode + 35.0), so reaching carries a
run-level shift too; the model's no-shift scenario for reaching does not hold.

## 2. The arm: NOP
- **What changes:** the seed-19/20 `env.sh` minus ` ONPOLICY_SHARDS_GCS=<v5 s0-s2> ONPOLICY_BATCH_FRAC=0.5`. All 64
  samples of a step then come from the demonstration stream (wall-recovery 0.18, quota 1:9:3:3), which doubles the
  demonstration draws. A difference therefore measures replacing the on-policy half-batch at fixed updates: label mix,
  keyframe exposure and window draws change with it, so it is not state coverage alone. Everything else is unchanged
  (tar `c29f33b9`, init `7bf83fe6`, keyframe 4, window 60 / 0.5, 300 steps, warmup 15, 4 GPUs). This is X1's never-run
  form, on seeds 17, 18 and 19.
- **Measured anchors:** with the on-policy half the reference reads osr_exec 45 / 39 / 53 (mean 45.7), v5 40; step 1250
  reads 29 (oracle 37); X3 (300 updates, X2's knobs, DART states in the on-policy slots) 28 (oracle 44, 16 too-early stops).
  Collision rate 0.505 (step 1250) -> 0.258 (X2), 0.201 (v5); never-reach 47 -> 31 (X2), three-run mean 29.7
  (`logs/nav_v5_trace/diag_extra_x2.txt`, `fail_taxonomy_x2.txt`). The re-plan names this pair as the missing test.
- **Planning assumption, not a bound:** NOP reads osr_exec 28-36, so D is -10 to -17 against 45.7. On osr_exec, step 1250
  reads 29 and X3 reads 28; X3's +7 is on the full-trace oracle and -1 on osr_exec. F10's +8/56 oracle from 500 earlier
  demonstration steps argues for a smaller drop (near -8, power about 0.2-0.3).
- **Cost:** three sequential 4-GPU jobs of about 58 min (measured 56:31-59:15): 2.9 block-h; two trace packs (about 25 min
  each) make about 3.7 block-h plus one single-GPU trace (or 2.9 block-h + 3.6 single-GPU h with all nine on `general`).
- **Three runs do not fit one 4-GPU job side by side:** each is a 4-rank FSDP2 job (batch 64 = 4 x 4 x 4, per-rank
  sampler seeds, peak 35.5 GiB per rank); one GPU changes the recipe and needs about four ranks' memory (estimate).
- **Retires:** DROP, "the 300 extra updates carry the reach gain" (and shows P1 resolves this size); UNRESOLVED, 3-vs-4
  P1 for smaller planned effects; ADOPT, the on-policy half.

## 3. Runner-up: DAG2 (DAgger round 2)
- **What changes:** a second on-policy set, collected by the X2-recipe seed-17 run on the same 150 `train_onpolicy_v5`
  episodes (v5 collector `nav_e2e_code_v5d_onpolicy`, 3 x 1 GPU x 55 min). It is mixed 0.25 + 0.25 with v5's set
  through the tested two-set path (`nav_e2e_code_v6comb2`, `ONPOLICY_B_*` with DONE pins).
- **Evidence (a target, not a measured rescue rate):** X2's 31 never-reach episodes (13 STOPs without reaching, 18 runs
  to the limit); 28 end blocked, a median 70% of forwards blocked in the last 30 steps (`NAV_X7_CLOSED_LOOP_STOP_20261202.md`
  section 1). The v5 states came from a policy moving differently: forward share 0.865 vs 0.659, turn starts 0.046 vs 0.328.
- **Planning assumption:** +3 to +9 (central +6). Round 1 cut never-reach by 37% and raised osr_exec by +16.7; round 2
  should give less. Power 0.15-0.20 (0.35 in the model).
- **Cost:** about 2.8 single-GPU collection hours, then 2.9 block-hours and nine traces. Pins exist only after the
  collection, so DAG2 is not built. A null at this power retires little.

## 4. Rejected options
| option | why not now |
|---|---|
| X8b (2 m STOP radius) and other STOP-label arms | stop role, read on the own rule (detects 21-26); X8 at 2.5 m moved its target failures from 10 to 9 near passes |
| FS1 seeds 18/19 (10x demonstration pool) | one seed read osr_exec 41, inside the reference's 39-53 |
| X4 (v5 + DART); instruction-grounding arms (X5/X6 type) | X3 (DART at 0.5) read osr_exec 28 with 16 too-early stops; no arm moved the branch gap (X2 0.13; X5 0.17, X6 0.04, X7 0.13) |
| STEPS 600 at fixed data; on-policy share 0.75 | no dose-response measured (steps 250 vs 300: osr_exec -3 / +1); 2 block-hours per run; 0.75 halves STOP-bearing demonstrations |
| soups, threshold recalibration | SOUP_NEUTRAL (osr_exec 41); the nested leave-one-scene-out STOP ceiling is 36 vs walk 33 |

## 5. What would let an improvement arm be detected, with cost
- **More runs:** 6 vs 6 detects 12.6, 8 vs 8 10.6 (three-run SD); +6 needs about 22 runs per side (0.97 block-h + 1.2
  single-GPU trace h per run).
- **More episodes:** with covariance at 71%, 252 fresh episodes give SD about 6.2 (detects 16.6), 736 about 6.0 (16.1); an
  evaluator tar with a second frozen list (not built) + 3.6 / 10.5 single-GPU h per run.
- **Another measure:** mean closest approach (X2-X2b gap 0.33 arm SDs vs osr_exec's 1.01) may carry less run-level noise;
  it does not score the benchmark and needs its own pre-fixed rule; no GPU.
- **A larger intervention:** a second on-policy round at scale (about 450 more episodes, 600 steps), effect unmeasured;
  about 8 collection GPU-h, a new manifest in collector and trainer, 2 block-h per run.

## 6. Reading rule (fixed before any NOP job exists)
`stage/nav_next/nop_reading_rule_v1.txt` (`22c0fa853c17...`), amended after the cross-check by `nop_reading_rule_v2.txt`
(`7cec4973eab7...`); reader `stage/nav_next/read_noise_series_nop.py` pins both (E1-E3 unchanged).
- **Rule 0:** the nine traces complete with parity and the frozen manifest. Each trace's bundle listing
  (`logs/bundle_ls.txt`) names only its run's `final_bundle/`. Each `run_summary` equals X2's except the seed and the
  absent on-policy block, with `nonfinite_steps` exactly 0 and a 64-hex digest. A resubmitted run needs a recorded
  `SEED_FAILED`. The reference totals must equal the vectors the last `REFERENCE_4RUNS` line prints, and the JSON's;
  production reads use the canonical paths only.
- **Measure and test:** osr_exec run totals; pooled t, df 5, significant iff |t| > 2.571. Harm gate:
  L90_own = D_own - 1.476 SE_own > -6. OWN_TEST: own t significant with D_own > 0.
- **Words, in order:** **DROP** (D_osr < 0, significant): the on-policy half carries the reach gain; DAG2 is built next.
  **ADOPT** (D_osr > 0, significant, gate holds): NOP is the base after a fourth run; recipe only with OWN_TEST PASS and P1
  item 6's confirmation (its criterion fixed in its own rule). **DROP** (D_osr > 0, significant, gate fails): harm to
  stopping not excluded; X2 stays the base. **UNRESOLVED**: no claim; reference seeds 21-22 and NOP seeds 20-22, then one
  EXPLORATORY read at 6 vs 6 (df 10; about 0.08 false positives over both reads; its ADOPT adopts nothing).

## 7. Build (all dry-run PASS; nothing submitted)
- **Training:** `logs/nav_next/jobs/bA_v6nd_p1s{17,18,19}/submit.sh` (`make_nop_job.sh`; held, 2:20, 4 GPUs); `dry_nop_job.sh`
  PASS 23:40 EST: reversal gives seed 19's and 20's `env.sh` byte for byte; helper, tar bytes, empty prefixes,
  `sbatch --test-only` "to start at", and no shard source in Orchard's submit shell all check out.
- **Traces:** `logs/nav_next/traces/nav_nop{17,18,19}t_p{0,1,2}_gen/` are X2's trace jobs up to names, writing to the new
  base `eval/diag_N0_navnext_caldev_trace/`. The env check and the gated dry run PASS for all nine. Packs `nopA` (17 p0-p2
  + 18 p0) and `nopB` (18 p1-p2 + 19 p0-p1) PASS DRY with `sbatch --test-only`; the ninth trace goes through the feeder.
- **Watches (tested, not started):** `feeder_nop.sh <J17> <J18> <J19>` (single-GPU feeder and death watch),
  `watch_pack_nop.sh`, and `finisher_nop.sh` (one `ARM_READOUT NOP <word>` line).
- **Tests** (`logs/nav_next/tests/`, seed 19's real outputs as stand-ins): watchers 6/6 (pack 180085: four TRACE_DONE;
  run 179926: SEED_DONE via the real gate), finisher 9/9, reader 13/13 + 10/10 (E1-E3 match the original; seed 19's traces
  as nop17 refused on their bundle listing; a disagreeing reference line refused), decisions 14/14, comparer 20/20.
  Diffs against every copied script: `stage/nav_next/*.diff`.

## 8. The decisive test: commands in order (given in full in the status file's `READY` lines)
1. Re-check with `dry_nop_job.sh` for each tag.
2. Submit each job held: `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < logs/nav_next/jobs/bA_v6nd_p1s17/submit.sh`,
   then the same for p1s18 and p1s19. The chain releases them in order (about 58 min each).
3. Mark the eight packed names skip in `logs/nav_next/feeder/`; start `feeder_nop.sh J17 J18 J19`, `finisher_nop.sh`.
4. After `SEED_DONE p1s18`, run `trace_pack_nop.sh submit nopA`; after `SEED_DONE p1s19`, run `... submit nopB`.
5. The result arrives as `ARM_READOUT NOP <DROP|ADOPT|UNRESOLVED>` once `REFERENCE_4RUNS` exists.

## 9. Risks
- **NOP improves no checkpoint;** it buys a decision on the lever and on P1's power. The spread rests on three runs (df 2).
- **Harm gate:** at a pooled own SD of 7.85-9.61 it needs D_own > +2.85 to +4.83, so a reach arm with no own-rule change
  is not carried forward. This binds every future reach arm.
- **Development data:** the 84 episodes' frames select each run's `best_bundle` (selection, no gradient); the traces
  score the final bundle. Failures: one resubmission per run (`p1s<seed>r`, after a recorded `SEED_FAILED`), by hand.

## 10. Cross-check (Astra 6.2 on the NV gateway, high, read-only; the Codex CLI was at its usage limit until 23:49)
`stage/nav_next/codex_read/final_nop_astra_v1.md`: **FIX-FIRST**; each finding fixed or answered before any NOP job exists.

| # | finding | answer |
|---|---|---|
| 1 MAJOR | the reference is not bound to the printed line | fixed: the reader parses the last line's vectors and accepts only canonical paths in production (tests V1, V2) |
| 2 MAJOR | rule 0 does not bind a trace to its checkpoint; the comparer is lax; retries are unchecked | fixed: `bundle_ls.txt` binding, `nonfinite_steps` exactly 0, hex digest, recorded `SEED_FAILED` (V3, V4, comparer 20/20) |
| 3 MAJOR | the second look is not P1 | fixed: the first read stays P1; the 6-vs-6 read is EXPLORATORY and adopts nothing (rule v2, V5) |
| 4 MAJOR | the effects are anchored, not measured; X3's +7 was -1 on osr_exec | accepted: they are planning assumptions; NOP is a ready ablation, not a validated control |
| 5 MINOR | the SD floor and the gate example | fixed: the integer floor is 5.74 at 46; the gate needs +2.85 to +4.83 |
| 6 NOTE | half-batch replacement; `SHARDS_GCS_URI` survives the scrub | accepted: section 2 says so; the dry run checks that Orchard's shell leaves it unset |
| 7 NOTE | selection exposure vs leakage; the guard fails open without a manifest | answered: the manifest ships in the pinned tar; the guard is the reference recipe's |

**Main objection:** the reader could certify the wrong trace, checkpoint or reference. **Answer:** inputs are now bound to
the run's `final_bundle` listing, its summary, a recorded retry and the printed reference vectors; each check is tested.

## Status
Done: choice, rule v1 + v2, build, tests, cross-check; nothing submitted; `READY` lines in `logs/nav_next/status.txt`.
Copy: `/data2/jjyeung/agent_project_data/distill_design/NAV_NEXT_ARM_P1_20261204.md`.
