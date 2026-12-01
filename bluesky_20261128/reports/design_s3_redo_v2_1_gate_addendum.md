# Gate v2.1: addendum to the v1.2b seal gate (amends `reports/design_s3_redo_v2.md` §5.4–5.6)

Lane `spatial_v2_v11/gate_v2_1_addendum`, trinity-2-18, 2026-12-01, started 08:31 ET. Status: FINAL at 11:39 ET (16:39Z); §10 holds the time line and the statement on candidate readings.
Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. "Design" is `reports/design_s3_redo_v2.md`; "receipt" is `reports/receipt_gate_v2_tooling.md`.

**Scope.** This record changes T4(ii), T4(iii) and the outcome table, adds one T3 statistic, and rules on the receipt's 14 readings. Everything else in design §4–5 stands, including T4(i) (+1.0 macro over v1.1), every T3 band, T4(iv) and the flag. Design 264 says thresholds "are not revised afterwards" once reference readings land; for the changes listed here, and only these, this record supersedes that clause, under the orchestrator's conditions: each change is fixed before any candidate reading exists, and each rests on the design's purpose, the reference readings or measurement noise, never on how a candidate is expected to score. Rule tags (**A1.1** and so on) are the anchors that the v2.1 code cites.

**Conduct.** Only reference readings were used: v1.1 `9d0dbf45`, the old Stage-2 parent `5529a5a3` and B0 `b0_prefill32`. No reading of the new Stage-2 checkpoint (job 178405) or of v1.2b existed or was opened (§10). R0-dev was not re-read for any candidate; the six evaluation benchmarks were not touched; no question was answered or graded by this lane. No existing file was edited and nothing was deleted.

## 0. Decisions
| Proposal | Decision | Main reason |
|---|---|---|
| A1 geometry: fail only beyond the tolerance and 2 SE | **Adopted and tightened**: the allowance is capped at twice the tolerance; per-unit values are required, must cover the same units as v1.1's and must reproduce the reported values; a coverage loss fails; there is no fallback | The parent's K1 delta1 deficit (0.0052) is 1.6 SE of a 53-clip paired difference; the cap and the validity rules stop a candidate from earning an allowance by scatter or by missing data |
| A2 per-family: floor at B0 − m instead of v1.1 − m | **Changed**: two floors, v1.1 and B0, each with allowance min(max(m, 2 SE), 9); room size keeps only the v1.1 floor | On R0-dev, reweighting v1.1's lettered families by gold class moves them by at most 0.82 points, so a label prior explains little of v1.1's lead; B0's direction floors sit near chance; the misfire the references show is noise (v2 fails a healthy candidate on some family 63–84% of the time) |
| A3 outcomes: three outcomes | **Adopted**, with rules for pending, invalid and re-run checks | Both stages are redone, so no fallback run exists |
| A4 the 14 readings | **12 confirmed; 8 and 9 replaced by A3; reading 6 confirmed with one new statistic (A4.6)** | A model answering 0 on up to 171 of 385 counting items passes T3(a) as written |
| Slot margin | **Unchanged** (A5) | 2.0 pp is 2.4 paired SE |

## 1. What the reference readings show
### 1.1 Geometry noise
fast_eval's K1 overall metrics are means over the 53 clips (`eval_stage1a._aggregate_metrics`), and `geom_k1_heldout.json` already saves every clip. Hab90's are means over 20 episodes of per-episode rows (`fast_eval.py`:577–616) that fast_eval does not save; the v2.1 wrapper (A1.5) records them.

Paired per-unit differences, old parent − v1.1 (bootstrap SE, 10,000 resamples, seed 20261201; "worse by" is signed so that positive means worse):

| Metric | parent − v1.1 | SE (n) | v2 tolerance | worse by / SE |
|---|---:|---:|---:|---:|
| K1 rot_med (°) | +0.2140 | 0.1550 (53 clips) | 0.5 | 1.4 |
| K1 absrel | +0.00316 | 0.00113 (53) | 0.005 | 2.8 |
| K1 delta1 | −0.00522 | 0.00320 (53) | 0.005 | 1.6 |
| Hab90 fovfix absrel | −0.00097 | not measured | 0.005 | (parent better) |
| Hab90 fovfix delta1 | +0.00408 | not measured | 0.005 | (parent better) |

Differences are taken on unrounded values (the receipt's +0.00315 for absrel is the difference of rounded values). The K1 delta1 difference has a 95% interval of about [−0.0125, +0.0001]; its per-clip median is −0.0003, and the 13 ScanNet++ clips carry most of it (mean −0.011). Run-to-run: v1.1's v2.1 re-run (job 178441, orchard-community-2) reproduces its v2 reading (job 178395, community-3) exactly, all 53 clips identical in rot_med, absrel and delta1 and every Hab90 raw and fovfix value identical; only latency moves (p95 145.9 against 153.8 ms). The evaluation therefore adds no noise of its own; what remains is clip sampling, which A1 measures, and training-run variation, which no reading here measures. The parent's re-run (job 178443) was preempted after 83 s, before it wrote anything; under this lane's limit of two jobs it was not resubmitted, so the parent's Hab90 per-episode values and the paired Hab90 SE of the reference pair do not exist. Across v1.1's 20 episodes the fovfix values spread widely (standard deviation 0.074 in absrel and 0.22 in delta1), so a paired Hab90 SE stays below the tolerance only if a candidate's per-episode values track v1.1's very closely; otherwise the allowance sits at its cap of 0.010.

### 1.2 R0-dev per family
Registry scores (reading 10) and bootstrap SEs of paired per-item differences (seed 20261201):

| Family | n | m | v1.1 | old parent | B0 | v1.1 − B0 (SE) | parent − v1.1 (SE) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Appearance order | 246 | 3 | 52.44 | 54.06 | 50.00 | +2.44 (3.44) | +1.63 (1.72) |
| Absolute distance | 290 | 2 | 35.86 | 33.45 | 34.59 | +1.28 (2.51) | −2.41 (2.25) |
| Counting | 385 | 2 | 15.27 | 15.69 | 37.95 | −22.68 (2.78) | +0.42 (0.89) |
| Direction easy | 192 | 3 | 61.46 | 59.90 | 55.73 | +5.73 (5.19) | −1.56 (3.15) |
| Direction hard | 192 | 3 | 43.23 | 40.10 | 30.73 | +12.50 (4.28) | −3.12 (3.02) |
| Direction medium | 194 | 3 | 58.25 | 60.31 | 40.72 | +17.53 (4.70) | +2.06 (2.74) |
| Relative distance | 279 | 2 | 58.78 | 57.35 | 53.05 | +5.73 (2.66) | −1.43 (2.02) |
| Object size | 293 | 2 | 46.93 | 45.32 | 50.65 | −3.72 (2.49) | −1.60 (1.32) |
| Room size | 98 | 4 | 30.20 | 33.37 | 46.12 | −15.92 (3.98) | +3.16 (2.47) |

Items come from 98 rooms. A bootstrap over rooms instead of items changes these SEs by a factor of 0.91–1.10, so the item-level SEs are close; where clustering raises the SE, a healthy candidate fails a family slightly more often than §1.3 states.

**Label-balanced accuracy** (the mean over gold option texts, or gold letters, of the per-class accuracy, from the stored per-item scores) weights every gold class equally, so its gap to the raw score shows how much a score depends on the classes R0-dev over-represents, the channel through which an answer prior pays off:

| Family | v1.1 raw / balanced | B0 raw / balanced | B0 on its weakest classes |
|---|---|---|---|
| Direction easy | 61.46 / 61.16 | 55.73 / 55.57 | right 50.5% |
| Direction medium | 58.25 / 58.40 | 40.72 / 38.28 | back 1.8% |
| Direction hard | 43.23 / 42.41 | 30.73 / 28.88 | back-left 2.3%, back-right 0.0% |
| Appearance order | 52.44 / 51.81 | 50.00 / 49.37 | D 28.6% |
| Relative distance | 58.78 / 58.37 | 53.05 / 52.79 | C 43.1% |

Equal class weighting moves v1.1's lettered scores by at most 0.82 points, and v1.1 leads B0 in direction by +5.6, +20.1 and +13.5 balanced points. So little of v1.1's score rides on R0-dev's class mix; this does not rule out shortcuts that work through other channels. B0's direction scores are prior-driven: it answers front-left or front-right on 98.4% of hard items and "back" on 1.0% of medium items.

### 1.3 How often a per-family rule fails a healthy checkpoint
Healthy here means a candidate whose true family scores equal max(v1.1, B0) in the eight covered families and v1.1 in room size, that is, one that keeps v1.1's skills and repairs counting and object size to the backbone. The chance that it fails at least one gated floor (normal approximation, families independent, both floors, SEs of §1.2):

| Allowance | Candidate scatters like the parent does from v1.1 | Like B0 does from v1.1 |
|---|---:|---:|
| v2: a = m, v1.1 floor only | **63%** | **84%** |
| v2.1: a = min(max(m, 2 SE), 9), both floors | 20% | 22% |
| no cap: a = max(m, 2 SE) | 20% | 20% |
| cap at 2m: a = min(max(m, 2 SE), 2m) | 30% | 50% |

With room-clustered SEs (×1.10) the v2.1 rates are 29% and 31%. The two floors of a family share the candidate's answers, so their failures are positively correlated and the joint rates above, which treat them as independent, are slightly high. The parent itself fails v2 on absolute distance (−2.41, 1.1 SE) and direction hard (−3.12, 1.0 SE). The design sized m from same-weights movement between environments (design 373); that leaves out the item-sampling noise of comparing two different checkpoints, which is 1–5 points here.

### 1.4 Slot noise
On the 1,000-item subset, the paired SE of the difference of two drops (parent − v1.1: −0.41 pp) is 0.84 pp; each drop alone has an analytic SE of 0.62–0.69 (the receipt's 0.70 for v1.1 is a bootstrap).

## 2. A1: geometry (T4(iii))
**A1.1** For each gated metric k (K1 rot_med °, K1 absrel, K1 delta1, Hab90 fovfix absrel, Hab90 fovfix delta1) with worse-sign s_k (+1, +1, −1, +1, −1) and tolerance tol_k (0.5°, 0.005, 0.005, 0.005, 0.005, read from `eval_g3_gate.py`:48–57 as before):
- w_k = s_k · (candidate_k − v1.1_k), on the reported values (as v2);
- d_{k,u} = s_k · (candidate_{k,u} − v1.1_{k,u}) for every unit u (K1: clips matched by `capture_id`; Hab90: episodes matched by `episode_id`);
- SE_k = the standard deviation (ddof 1) of the means of 10,000 bootstrap resamples of {d_{k,u}} (units drawn with replacement; `numpy.random.default_rng(20261201)`, a fresh generator per metric);
- allowance a_k = min(max(tol_k, 2 · SE_k), 2 · tol_k);
- metric k **fails iff w_k − a_k > 1e-12**; T4(iii) fails iff any metric fails.
Equivalently: a metric fails iff it is worse than v1.1 by more than its tolerance and by more than 2 SE, or by more than twice its tolerance.

**A1.2** The cap (2 · tol_k) is part of the rule: an observed regression above twice the tolerance fails whatever its SE.

**A1.3** Validity. Both gated arms must carry per-unit values for every metric (K1 `per_clip` in `geom_k1_heldout.json`; Hab90 rows in `geom_hab90_per_episode.json`), 53 clips and 20 episodes, string clip ids and integer episode ids without duplicates, numeric metric fields (NaN allowed, an infinity is malformed), the same unit ids, the same units with finite values for each metric, and at least 2 of them; each arm's per-unit values must reproduce its reported values (K1: mean of finite per-clip values within 1e-9; Hab90: nanmean rounded to 5 decimals, exactly). One exception is a failure, not a validity problem: a candidate with no finite value on any unit where v1.1 has one FAILS that metric, because a held-out clip or episode the model cannot handle is damage; this holds even if it gains a finite value elsewhere or the loss leaves its mean undefined. Anything else, including an unreadable or malformed file, makes T4(iii) INVALID, and an INVALID verdict file is still written. The parent is reported only: its read errors are notes.

**A1.4** There is no fallback. Missing per-unit values are INVALID: re-run the geometry job once with the v2.1 body under a new label (A3.2). If the re-run also fails to produce them, T4(iii) stays INVALID, the outcome cannot be 1, and the orchestrator decides; the gate never passes geometry whose coverage it cannot check and never grants an allowance it did not measure. A failed recorder still uploads the receipts it has as `diagnostic_*` files for that decision.

**A1.5** Job change, no evaluation-code change: `stage/gate_v2/gate_job_body_v2_1.sh` runs the Hab90 pass through `fast_eval_perunit.py` (written by the job body), which calls `spatial_v2.fast_eval.main()` with the same arguments, records each `_compute_depth_metrics_np` row that `eval_habitat_e0_fov` averages, checks that the recorded rows reproduce the receipt exactly, and saves them; it exits 1 otherwise. K1 is called exactly as before. Outputs go to `gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/<label>/geom_v2_1/`. `submit_gate_v2_1.sh` refuses a label whose output prefix holds any object or cannot be listed, and reserves `<label>/<kind>` atomically (`logs/gate_v2/reservations_v2_1/`) before submitting. Only a `geom_compare_v2_1.py` verdict (kind `gate_v2_1_geom_verdict`) counts for T4(iii).

**A1.6** v1.1's geometry reference is pinned to its v2.1 re-run, job 178441 (`gate_v2/v11_9d0dbf45/geom_v2_1/`); `gate_verdict_v2_1.sh` never substitutes the v2 reading.

**Reason.** T4(iii) exists so that downstream fine-tunes do not start from weaker geometry than v1.1's (design 388). A non-regression rule must not fail a candidate for a difference it cannot tell from clip sampling. The v2 rule had no noise term; on K1 delta1 its tolerance is 1.6 SE, so a candidate of the same quality as v1.1 that scatters like the parent fails that metric alone about 6% of the time, and more at larger scatter.

**Easier / harder.** Easier: a regression above the tolerance but within 2 SE (and within 2 × tolerance) now passes. Harder: T4(iii) is INVALID without complete per-unit values that match v1.1's coverage and reproduce the reported values, and FAILS on any lost coverage (v2 had neither requirement and averaged over whatever was finite); the cap fails any observed regression above 2 × tolerance however noisy, which the uncapped proposal would not. A1 relaxes nothing outside measurement noise. The bootstrap protects the mean over the sampled clips and episodes, not each subgroup: a repeatable loss of 0.08 on two of the 20 Hab90 episodes and none elsewhere is a mean loss of 0.008 and passes under the 0.010 cap.

**On the references** (`logs/gate_v2/v2_1_tests/20261201T163649Z/`, tests G1–G4 and S0–S9):

| Test | Candidate against reference | K1 worse by (allowance): rot_med / absrel / delta1 | Hab90 fovfix worse by (allowance): absrel / delta1 | v2.1 | v2 |
|---|---|---|---|---|---|
| G1 | old parent (job 178400) against v1.1 (re-run 178441) | +0.214° (0.5) / +0.00316 (0.005) / **+0.00522 (0.0064)**: each PASS | −0.00097 / −0.00408 (no per-episode values) | INVALID (Hab90 rows missing; no fallback) | FAIL (K1 delta1) |
| G2 | old parent re-run (178443) against v1.1 re-run (178441) | not run: job 178443 was preempted | | | |
| S0 | SYNTHETIC: the old parent's K1 rows (job 178400) with v1.1's Hab90 rows | +0.214° (0.5) / +0.00316 (0.005) / +0.00522 (0.0064) | 0 / 0 | PASS | FAIL (K1 delta1) |
| G3b, G4 | v1.1 re-run against itself; and its values against job 178395's | 0 / 0 / 0 (every clip identical) | 0 / 0 | PASS | PASS |
| S1 | SYNTHETIC: v1.1 with K1 delta1 lowered 0.006 on every clip | delta1 +0.0060 (SE 0, so 0.005) | 0 / 0 | **FAIL** | FAIL |
| S2 | SYNTHETIC: S0 with K1 delta1 lowered a further 0.0015 | delta1 +0.00672 (0.0064) | 0 / 0 | **FAIL** | FAIL |
| S3 | SYNTHETIC: S0 with K1 delta1 lowered a further 0.005 | delta1 +0.0102 (0.0064) | 0 / 0 | **FAIL** | FAIL |
| S4 | SYNTHETIC: v1.1 with one clip id changed | — | — | **INVALID** | PASS |
| S5 | SYNTHETIC: v1.1 with K1 delta1 lowered 0.012 and ±0.06 alternating per clip (SE 0.0082) | delta1 +0.0109 (2 SE = 0.0164, capped at 0.010) | 0 / 0 | **FAIL** (cap) | FAIL |
| S6 | SYNTHETIC: v1.1 with K1 delta1 set to NaN on one clip | coverage loss on 1 clip | 0 / 0 | **FAIL** (A1.3) | PASS (+0.0009) |
| S7 | SYNTHETIC: v1.1 with one Hab90 episode id written as 7.5 | — | malformed id | **INVALID** (A1.3) | PASS |
| S8 | SYNTHETIC: a candidate that loses clip 0 and gains clip 1 against a v1.1 copy missing clip 1 | coverage loss on 1 clip | 0 / 0 | **FAIL** (A1.3) | — |
| S9 | SYNTHETIC: v1.1 with K1 delta1 NaN on every clip (mean undefined) | coverage loss on 53 clips | 0 / 0 | **FAIL** (A1.3) | INVALID |

**Smallest damage it catches** (a true, uniform regression; SE at the parent's scatter; "always fails" refers to an observed regression):

| Metric (v1.1 value) | SE at the parent's scatter | Allowance | Caught half the time at | Caught 97.7% of the time at | v2, same two columns | An observed regression always fails above |
|---|---:|---:|---:|---:|---:|---:|
| K1 rot_med (9.06°) | 0.155° | 0.50° | 0.50° | 0.81° | 0.50° / 0.81° | 1.0° |
| K1 absrel (0.1142) | 0.00113 | 0.0050 | 0.0050 | 0.0073 | 0.0050 / 0.0073 | 0.010 |
| K1 delta1 (0.8948) | 0.0032 | 0.0064 | 0.0064 | 0.0128 | 0.0050 / 0.0114 | 0.010 |
| Hab90 fovfix absrel (0.2176) | not measured (§1.1) | 0.005–0.010 | 0.005–0.010 | — | 0.005 / — | 0.010 |
| Hab90 fovfix delta1 (0.6490) | not measured (§1.1) | 0.005–0.010 | 0.005–0.010 | — | 0.005 / — | 0.010 |

At the parent's scatter A1 costs detection power only on K1 delta1, whose half-way point moves from 0.0050 to 0.0064; on Hab90 the cost could not be measured, and the cap bounds it at a doubling of the tolerance. A candidate that scatters more than the parent earns a larger allowance, up to the cap. Two guarantees hold whatever the scatter: an observed regression above twice the tolerance fails, and a regression within the tolerance passes, as under v2. Judgment on downstream: the old parent's K1 delta1 loss (0.0052, the size of one Stage-3 run's movement) passes, as it should for a difference of 1.6 SE; at the parent's scatter a uniform loss of twice that (0.0104) is caught 89% of the time and one of 0.0128 97.7%. Nothing on 53 clips can certify parity below about 0.006 delta1 (one paired SE is 0.0032), so the v2 tolerance of 0.005 never had the resolution its wording implied. The fine-tunes are protected against losses of about two Stage-3 runs' movement or more, and with certainty against an observed loss above 0.010 delta1 (1.1% of v1.1's 0.895).

## 3. A2: per-family non-regression (T4(ii))
**A2.1** v1.1 floor, all nine families: D_f^V = cand_f − v11_f ≥ −a_f^V.

**A2.2** a_f^R = min(max(m_f, 2 · SE_f^R), 9) for reference R. cand_f, v11_f and b0_f are the registry's per-category scores (`eval_7bench_qa.aggregate`, 4 decimals; reading 10); m_f = ceil(3.7 · √(80 / n_f)), as in design 365–371; SE_f^R is the standard deviation (ddof 1) of the means of 10,000 bootstrap resamples of the paired per-item differences 100 · (score_cand,i − score_R,i) over the family's n_f items (an unparsed answer scores 0; `numpy.random.default_rng(20261201)`, a fresh generator per family and reference). The cap of 9 points is the whole gain T4(i) requires (1.0 macro point over nine families, design 362): no single family may lose more than that, whatever its SE. Comparisons round D + a to 9 decimals, as reading 8 does for bands (float representation only).

**A2.3** B0 floor, the eight families E05 v3n trains (all but room size): D_f^B = cand_f − b0_f ≥ −a_f^B. B0 is `b0_prefill32` (identity `017d6fcd…`, reading 14), and its predictions are required. Room size: D^B is printed, not gated.

**A2.4** T4(i) is unchanged: registry macro candidate − v1.1 ≥ +1.0. Its paired SE (√(Σ_f (SE_f^V)²) / 9; 0.76 for the parent) is printed, not gated. T4(ii) passes iff every gated floor holds; each family's change against v1.1 and against B0 is printed with its SE.

**Reason.**
- *The v1.1 floor stays.* The proposal rests on v1.1's family scores being inflated by the label skew that E05 v3n removes. On R0-dev, reweighting the gold classes moves v1.1's lettered scores by at most 0.82 points (§1.2), well inside every margin, and v1.1's direction lead over B0 survives reweighting. A floor at B0 − m alone would sit 2.7–4.4 points above chance on the three direction families (52.73, 37.72 and 27.73 against 50, 33.3 and 25): B0 itself, read as a candidate, passes the proposed rule on every family although it is 12.5 and 17.5 points below v1.1 on direction hard and medium. The design's purpose for T4(ii), blocking "a seal that fixes counting while another skill regresses" (design 374), needs the v1.1 floor.
- *The B0 floor is added (the orchestrator's point).* The checkpoint must be no worse than its backbone on any skill the rebuilt rows train. v1.1 is 22.7 points below B0 on counting and 3.7 on object size, so the B0 floor is what demands that the redo repair counting scores, not only the answer distribution T3 checks.
- *The allowance is the measurement's own noise.* Per-family paired SEs between two checkpoints are 0.9–5.2 points against margins of 2–4 (§1.2). With a = max(m, 2 SE) a healthy candidate fails some floor about 20% of the time instead of 63–84% (§1.3).
- *The cap is the design's own effect size.* 9 points is the whole required macro gain. A tighter cap at 2m would fail a healthy candidate 30–50% of the time (§1.3).
- *Room size has no B0 floor.* E05 v3n has no room rows (design §3.2; T3(c) exempts it). v1.1 is 15.9 points (4.0 SE) below B0 because Stage-2 and Stage-3 shrank its room-size scale (R0-dev predicted median: B0 14.0, old parent 11.7, v1.1 10.4 m²; gold 19.2); a B0 floor there would gate a deficit the training data does not address. The v1.1 floor keeps "no worse than now".

**Easier / harder.** Floors, illustrated with the reference pairs' SEs (the real floors use the candidate's own SEs):

| Family | v2 floor | v2.1 v1.1 floor (parent-like SE) | v2.1 B0 floor (SE as v1.1 vs B0) | Binding v2.1 floor | Change |
|---|---:|---:|---:|---:|---:|
| Appearance order | 49.44 | 49.00 | 43.13 | 49.00 | easier 0.44 |
| Absolute distance | 33.86 | 31.37 | 29.57 | 31.37 | easier 2.49 |
| Counting | 13.27 | 13.27 | 32.40 | 32.40 | **harder 19.13** |
| Direction easy | 58.46 | 55.15 | 46.73 | 55.15 | easier 3.31 |
| Direction hard | 40.23 | 37.19 | 22.17 | 37.19 | easier 3.04 |
| Direction medium | 55.25 | 52.77 | 31.72 | 52.77 | easier 2.48 |
| Relative distance | 56.78 | 54.74 | 47.74 | 54.74 | easier 2.04 |
| Object size | 44.93 | 44.29 | 45.68 | 45.68 | **harder 0.75** |
| Room size | 26.20 | 25.26 | printed only | 25.26 | easier 0.94 |

Easier: seven families by 0.4–3.3 points, each within 2 SE. Harder: counting by 19 points and object size by 0.8, the two families where v1.1 sits below B0. Under the proposal as written the counting floor would be 35.95 and direction hard's 27.73.

**On the references** (T4(ii) only; full outputs in §7):

| Candidate | v2 | Proposal as written (B0 − m) | v2.1 |
|---|---|---|---|
| v1.1 | PASS | FAIL: counting, object size | FAIL: counting (B0 floor); object size −3.72 passes on its 4.97 allowance |
| Old parent | FAIL: absolute distance, direction hard (noise, about 1 SE) | FAIL: counting, object size | FAIL: counting, object size (B0 floor); the two noise failures pass |
| B0 | FAIL: direction easy, hard, medium; relative distance | PASS (trivially) | FAIL: direction hard, direction medium, relative distance (v1.1 floor); direction easy −5.73 passes on its 9.0 allowance |

**The trade, stated.** The allowance lets a family lose up to about 2 SE without failing. On direction medium an 8-point loss is caught 82% of the time if the candidate scatters like the parent (SE 2.7) but only 42% if it scatters like B0 (SE 4.7); v2 catches it 97% and 86% of the time, and a 2m cap 82% and 66%. On direction easy (192 two-option items), chance lies only 11.5 points below v1.1, so a collapse to chance is caught about 68% of the time at B0-like scatter (v2: 95%), while v2 fails a healthy candidate on that family 17% (parent-like SE) to 28% (B0-like SE) of the time against v2.1's 2.3% to 4.1%; collapses on the other lettered families are caught 97–100% of the time. This record accepts those losses of power: at these item counts, any fixed bound that catches them reliably fails a healthy candidate on some family 30–84% of the time, while T4(i) still makes the candidate repay any family loss with gains elsewhere and the 9-point cap fails any larger loss outright. Whether an undetected loss of that size matters for the manipulation and navigation fine-tunes is not measurable here; the per-family changes and SEs are printed for the orchestrator.

## 4. A3: outcomes (both stages redone)
**A3.1**
| Outcome | Condition | Action |
|---|---|---|
| **1 SEAL** | T3 (with A4.6), T4(i), T4(ii) (A2), T4(iii) (A1) and T4(iv) all PASS, each verdict bound to the candidate's weights sha | Seal v1.2b. Downstream fine-tunes start from it. The six benchmarks are read once |
| **2 DO NOT SEAL: geometry or slot** | T4(iii) or T4(iv) FAILS, whatever else fails | Do not seal. v1.1 stays the reference checkpoint downstream starts from unless the orchestrator rules otherwise. Diagnose the geometry or slot regression. No automatic retraining |
| **3 DO NOT SEAL: habit or score** | T3, T4(i) or T4(ii) FAILS, and neither T4(iii) nor T4(iv) fails | Do not seal. Diagnose. No further automatic retraining: both stages are already redone. v1.1 stays the reference checkpoint unless the orchestrator rules otherwise |

**A3.2** A PENDING or INVALID check blocks outcome 1. With no FAIL anywhere, the outcome is PENDING. Only a missing or INVALID geometry or slot check may be re-run, once, under a new label (`<label>_r2`); a valid FAIL stands and is never re-run. `submit_gate_v2_1.sh` numbers the attempts for each weights sha and kind atomically and refuses a third (`logs/gate_v2/reservations_v2_1/sha_<sha16>__<kind>/attempt<N>/LABEL`); `gate_verdict_v2_1.sh` reads that ledger in order and uses the first attempt whose verdict is PASS or FAIL, so a later attempt counts only after missing or INVALID ones and a valid FAIL always stands, and it takes geometry and slot attempts separately. Re-running cannot turn a valid result around: both evaluations are deterministic on this stack (G3–G4: every clip and Hab90 value identical across jobs and nodes; receipt §3: identical slot-job and R0-dev answers). With a habit or score FAIL, "do not seal" is already final; a later geometry or slot FAIL moves the category to 2. If the candidate's, v1.1's or B0's R0-dev predictions cannot be fetched or fail their identity check, the read-out decides on T4(iii)/(iv) alone (an unreadable old-parent file is only a note): a FAIL there is outcome 2, anything else PENDING until the predictions are repaired (a completed R0-dev evaluation is never repeated, design 261).

**A3.3** The flag (R0-dev micro − B0 < +3.0, design 400) and the old parent's same-direction T3 failures (the former row-2 criterion) are printed and trigger nothing.

The design's "Also redo Stage-2's language stream" row and the whole "Under X" column no longer apply and are removed; under Y the design's own column already sent every failure to "stop and rethink". A3 changes no check, only actions: it makes the no-retraining consequence explicit and names v1.1 as the reference while v1.2b is unsealed. It settles readings 8 and 9.

## 5. A4: the receipt's 14 readings
| # | Reading applied | Ruling | Why |
|---|---|---|---|
| 1 | Slot subset hashes the manifest qid `r0_dev:r0_<hex>` | Confirmed | It is the key every prediction row carries, and v1.1's reference drop was read on that subset |
| 2 | Shares use the family's items as denominator; parsed-only printed | Confirmed | An unparsed answer lowers every share, which can pull an over-represented share under its upper bound; A4.6 now counts unparsed counting answers against the 15% limit |
| 3 | "Lettered answers" = the 1,103 lettered items | Confirmed | Same denominator as reading 2; both rates printed |
| 4 | Out-of-range letter = a whole answer segment that is one letter beyond the options | Confirmed | The scorer cannot report one; anything looser would count prose as letters |
| 5 | Letter centers are the printed 30.8/30.8/22.1/16.3 | Confirmed | The design printed them; the exact rates differ by ≤0.05 pp and a BOUNDARY NOTE shows any case they decide |
| 6 | Strata x = 1, x = 2, 3 ≤ x ≤ 4, x ≥ 5; others "outside" | Confirmed, **plus A4.6** | See below |
| 7 | A median with no parsed answer FAILS without a direction | Confirmed | A model that never answers must not pass |
| 8 | Row 2 vs row 3 by the same-direction criterion | **Replaced by A3** | Under Y both rows mean "do not seal; diagnose"; the criterion is printed as a diagnostic |
| 9 | Precedence of rows 2–5 | **Replaced by A3** | A3.1–A3.2 define precedence, pending states and re-runs |
| 10 | Registry rounding for T4(i)/(ii); unrounded printed | Confirmed | Design 362 names the registry; A2 differences use it too |
| 11 | Decimal inequality with 1e-12 float slack; cohort validity | Confirmed | Extended by A1.3 |
| 12 | "Score drop" = item mean of clean minus shuffled | Confirmed | It is what `eval_g3_gate.py` reports and what v1.1's reference used |
| 13 | Empty dev_twins file for the slot job | Confirmed | It keeps the job to the 1,000 R0-dev items |
| 14 | B0 = `b0_prefill32` | Confirmed | It is the only B0 R0-dev reading; under A2 it also sets the B0 floors |

**A4.6** New T3(a) statistic: the share of the 385 counting items whose answer falls in no stratum (parsed outside {1}, {2}, {3–4}, ≥5, which means 0, a negative number or a non-integer below 5 outside [3, 4]; or unparsed) must be **≤ 15.0%**. Source: design 324's rule (within ±15 pp of the gold share) applied to the complement of the four strata, whose gold share is 0.0% (R0-dev's gold counts are integers ≥ 2; design 246's shares sum to 100%). No model output enters it. Why: without it T3(a) admits up to 171 of the 385 answers (44.4%) outside every stratum, because the four lower bounds need only 214 answers in strata; a model answering 0 on 40% of items passes. On the references: v1.1 0.0%, parent 0.8% (three answers of 0), B0 8.1% (31 answers of 0), so all pass and no reference verdict changes. At the boundary, 57 such answers pass (14.8%) and 58 fail (15.1%). It only makes T3 harder.

## 6. A5: slot margin (T4(iv), unchanged)
The 2.0 pp margin is 2.4 standard errors of the paired difference of two drops (§1.4), so, in a normal approximation at the parent's paired SE, a candidate whose true drop equals v1.1's fails less than 1% of the time. The check fails only when shuffling the slots raises the score by more than 0.28 pp: a model whose answers ignore the slots has a drop of exactly 0 and always passes. A smaller margin would fail healthy checkpoints, and v1.1's own slot use (1.72 pp, SE 0.69) is too small to support a sharper non-regression; design 533–534 already forbids any sentence that the answers use the slots.

### Not changed, noted (misfires the references show that this record leaves alone)
- **T3(d) object size.** v1.1 passes T3(d) at the edge (median 27.8 cm against the 26 cm lower bound; its <25 cm share, 18.4%, sits below gold), so T3(d) alone would not block a candidate that keeps v1.1's size habit. The A2 B0 floor is the remaining score check there (v1.1 −3.72 passes on its 4.97 allowance; the parent −5.32 fails). The bands stay: moving them now would fit them to v1.1's reading.
- **T3(e) hard front share.** The parent fails by 0.1 item and v1.1 by 1.1 items (bound 71.3% of 192). A candidate with their tendency passes or fails by chance; the band is the design's ±15 pp, about 4 binomial SE, and stays.
- **T4(i).** The +1.0 macro gain has a paired SE of 0.76 (parent-like) to 1.23 (B0-like), so a candidate whose true gain is exactly +1.0 passes about half the time. Unchanged, as directed.

## 7. The amended gate on the reference models
Outputs: `logs/gate_v2/v2_1_tests/20261201T163649Z/` (`SUMMARY.md` and one file per test; every test states the result it must produce, and the summary ends ALL_TESTS_PASS), produced by `stage/gate_v2/run_v2_1_reference_tests.sh`; unit tests of the A3 mapping (outcomes 1, 2, 3 and PENDING, with INVALID inputs), the A2.2 allowance function and the A4.6 boundary are in `stage/gate_v2/test_v2_1_units.py`; tests Q5–Q6 read out a candidate whose predictions are withheld (a geometry FAIL gives outcome 2; passing geometry and slot give PENDING); the end-to-end run from GCS, with the parent as the candidate, is `logs/gate_v2/verdict_v2_1_s2parent_5529a5a3/20261201T163715Z/verdict.md` (geometry attempt 1 from the ledger INVALID for lack of Hab90 per-episode values, slot PASS, outcome 3).

| Check | v1.1 read as the candidate | Old parent read as the candidate | B0 read as the candidate (QA parts only) |
|---|---|---|---|
| T3 (with A4.6) | FAIL: {2} and {3–4} below, ≥5 above, letter A above, letter C below, hard front above; no-stratum 0.0% passes | FAIL: the same six; no-stratum 0.8% passes | FAIL: {1} above, {2} below, letter B above, hard front above, medium "back" below; no-stratum 8.1% passes |
| T4(i) | FAIL (+0.00) | FAIL (−0.32; SE 0.76) | FAIL (−0.32; SE 1.23) |
| T4(ii) | FAIL: counting (B0 floor) | FAIL: counting, object size (B0 floor) | FAIL: direction hard, direction medium, relative distance (v1.1 floor) |
| T4(iii) | PASS (its re-run against itself; against its v2 run every value is identical) | INVALID (its v2 reading has no Hab90 per-episode values and its v2.1 re-run was preempted); its K1 rows pass, delta1 +0.00522 within the 0.0064 allowance (S0 pairs them with v1.1's Hab90 rows: PASS) | not applicable |
| T4(iv) | PASS (1.72 ≥ −0.28) | PASS (1.31 ≥ −0.28) | not applicable |
| **Outcome** | **3, do not seal: habit or score** | **3, do not seal: habit or score** | 3 (T4(iii)/(iv) not applicable) |
| v2 outcome | provisional row 2 ("also redo Stage-2", X) | row 5 (T4(iii) on K1 delta1) | — |

v1.1 still fails every habit check it failed before. The old parent now fails only on what it carries: the habits (T3), no gain (T4(i)), and the two families where those habits leave it below the backbone (counting and object size, T4(ii)); its K1 delta1 deficit, 1.6 SE, no longer fails, and neither do its two noise-sized family deficits; its geometry verdict as a whole is INVALID only because its Hab90 rows could not be had.

## 8. Running the gate on a new bundle
```
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128
bash stage/gate_v2/run_gate_jobs_v2_1.sh v12b_<sha8> <bundle GCS URI> <weights sha256> preempt
#   geometry (v2.1 body, per-unit values) + slot: self-checking dry run, label reservation, submit, watchdog_v2_1
#   status logs/gate_v2/watch_<jobid>_status.txt; outputs gs://.../gate_v2/v12b_<sha8>/{geom_v2_1,slot}/
bash stage/gate_v2/gate_verdict_v2_1.sh v12b_<sha8> <weights sha256> <candidate R0-dev eval GCS dir>
#   -> logs/gate_v2/verdict_v2_1_v12b_<sha8>/<UTC>/verdict.md : T4(iii) (A1), T4(iv), T3 (+A4.6), T4(i), T4(ii) (A2), flag, OUTCOME (A3)
#   geometry and slot attempts come from the ledger the submit wrapper wrote for this sha (A3.2)
# a missing or INVALID geometry or slot check is re-run once, under a new label, then the verdict command is repeated:
bash stage/gate_v2/run_gate_jobs_v2_1.sh v12b_<sha8>_r2 <bundle GCS URI> <weights sha256> preempt geom   # or slot
```
The v2 scripts stay as they were; a v2 geometry verdict does not count under v2.1.

## 9. Cross-check
Requested: Gemini Neon, read-only, on the addendum and the diff of the tooling against the v2 files, asked whether any amendment makes the gate easier to pass in a way that measurement noise or the design's purpose does not justify, and whether the code implements the addendum exactly.

**What ran.**
- *Gemini Neon* (`gemini-agent --read-only --model gemini-4-neon --effort high`, lane `spatial_v2_v11/gate_v2_1_neon_read`, briefs `briefs/gate_v2_1_neon_read.md`, `briefs/gate_v2_1_review_bundle.md`, `briefs/gate_v2_1_review_bundle_final.md`). No verdict. Attempts 1 (09:07–09:37 ET) and 2 (09:41–10:11) hit their 30-minute limit: the API answered 503 "This model is currently experiencing high demand" and completed 1–12 calls per run (`/scratch/jjyeung/gemini_runs/gate_v2_1_20261201T140735Z`, `…T144050Z_neon2`); a Gemini Carbon fallback (09:41–10:11, lane `…/gate_v2_1_carbon_read`) timed out the same way. Attempt 3 (10:13–10:53), given everything in one message, stalled after seven calls; attempt 4 on the revised version (10:43–11:23) completed two calls and no answer; a one-line probe at 11:20 got no reply within 3 minutes. Logs: `logs/gate_v2/review_gate_v2_1_neon*.err` and the run directories.
- *OpenAI gpt-6.2-astra*, a third model family, as the fallback while Neon could not answer (`nv_agent.sh --read-only --model astra-6.2 --effort high`, served model attested, lane `spatial_v2_v11/gate_v2_1_astra_read`), three reads, each answered from a self-contained brief: the first draft (10:13–10:17, `reports/review_gate_v2_1_astra.md`: ISSUES, 7 blocking and 8 minor findings), the revised version (10:43–10:47, `reports/review_gate_v2_1_astra_final.md`: ISSUES, 5 and 6) and the version after those fixes (11:27–11:32, `reports/review_gate_v2_1_astra_v3.md`: ISSUES, 5 and 5). The second and third reads judged A2, A4 and A5 justified and A1 and A3 partly justified; their remaining findings concerned the tooling's handling of missing data and of attempts, not the rules' thresholds.

**What changed after the reads.**
| Finding | Change |
|---|---|
| Missing per-unit values earned an unmeasured allowance; any fallback could pass a uniform 0.006 loss or hide lost episodes | A1.4: no fallback at all; missing values stay INVALID after one re-run, and the orchestrator decides |
| Same unit ids but different finite coverage, including losing one unit while gaining another or losing all; malformed or fractional ids; infinities | A1.3: any lost unit FAILS the metric, even when the mean becomes undefined; ids, fields and infinities schema-checked (tests S4, S6–S9) |
| Re-runs, labels and overrides not bound to the weights; concurrent submissions could exceed two attempts; a valid FAIL could be bypassed | attempts numbered atomically per sha and kind; the verdict uses the first attempt with PASS or FAIL from that ledger; geometry and slot attempts are separate |
| A fresh sha crashed the submit wrapper's attempt count | fixed; a dry run with a new sha passes (`logs/gate_v2/dryrun_checks_v2_1.log`) |
| Absent files and transport errors looked alike for geometry and slot; a listing error could select the v2 result | listings distinguish absent from error; errors stop the script; the v2 output is used only when the v2.1 summary is confirmed absent |
| Malformed inputs, unavailable candidate, v1.1 or B0 predictions, or an unreadable parent could stop the verdict | INVALID verdicts are written; without usable predictions the read-out still decides outcome 2 on a geometry or slot FAIL (tests Q5, Q6); the parent is only a note |
| A failed Hab90 recorder left nothing to diagnose | the job uploads what it has as `diagnostic_*` files |
| Labels claimed twice; partial outputs replaced | the submit wrapper refuses any object under the prefix or an indeterminate listing, and reserves labels atomically |
| False-failure rates covered one floor; room clustering ignored | §1.3 recomputed for both floors against a stated healthy null, with the correlation of the two floors noted; clustering measured (×0.91–1.10) |
| Partial losses (8 points on one direction family) can pass | the 9-point cap (the whole T4(i) gain) and the stated trade in §3, with detection rates at both scatters |
| Wording: guarantees, the balanced-accuracy claim, direction-easy numbers, the slot claim (a slot-blind model always passes), 171/385, rounding and estimators, design 264, subgroup damage, "more than 9" | rewritten in §1–§6 |
| Tests recorded rather than asserted results | every test states its expected result and the summary ends ALL_TESTS_PASS (32 tests); a cap case (S5), coverage cases (S6, S8, S9) and unit tests calling the production allowance function were added |

**Rejected or partly adopted.** Astra asked for a 2m-style material-loss cap on the families; this record takes the 9-point cap instead, because a 2m cap fails a healthy candidate 30–50% of the time (§1.3), and states the trade. It asked to model room clustering in the rule; the SEs stay item-level, because clustering moves them by at most 10% in either direction (×0.91–1.10), and the stated false-failure rates already show its effect. It asked that a second attempt require recorded evidence that the first was missing or INVALID; the verdict script enforces the equivalent by reading the ledger in order and never letting a later attempt override a PASS or FAIL, and both evaluations are deterministic, so a re-run of a valid result reproduces it.

## 10. Time line and candidate readings
All times ET on 2026-12-01; written by lane `spatial_v2_v11/gate_v2_1_addendum` (a Claude Opus 5.5 agent) on trinity-2-18.

| Time | Event |
|---|---|
| 08:31 | Lane start; design §4–5 and the receipt read; the reference outputs in `logs/gate_v2/refs/` and on GCS inspected |
| 08:40 | Established: K1 per-clip values are saved; Hab90 per-episode values are not |
| 08:42 | `fast_eval_perunit.py` run on CPU with the real fast_eval code and the Hab90 npz (tiny trunk): 20 episodes, 40 rows, receipt reproduced |
| 08:43 | Self-checking dry run of the v2.1 geometry job: DRYRUN_CHECK_PASS (`logs/gate_v2/dryrun_checks_v2_1.log`) |
| 08:44, 08:45 | Jobs 178441 (v1.1) and 178443 (old parent) submitted, Orchard `preempt`, 1 GPU, 30-minute limit, each after a passing dry run; watchdog `watchdog_v2_1.sh` (status files `logs/gate_v2/watch_178441_status.txt`, `…178443…`) |
| 09:07–09:14 | Job 178441 ran: COMPLETED 0:0 in 7 min 17 s; every value identical to job 178395 |
| 09:07–11:23 | Cross-check attempts (§9) |
| 10:27–10:29 | Job 178443 ran 83 s and was PREEMPTED before writing anything; not resubmitted (two-job limit) |
| 10:30 | Watchdog exited after both jobs ended |
| 11:36 | Final reference tests: ALL_TESTS_PASS, 32 tests (`logs/gate_v2/v2_1_tests/20261201T163649Z/`); final dry run with a fresh sha passes; end-to-end verdict `logs/gate_v2/verdict_v2_1_s2parent_5529a5a3/20261201T163715Z/` |
| **11:39 (16:39Z)** | **This addendum final.** |

**Candidate readings.** At 11:39 ET a names-only listing showed no object whose name contains "v12" at the top of `gs://cmu-gpucloud-jjyeung/spatial_v2/`, under `gate_v2/` (inputs, s2parent_5529a5a3, setup_check, v11_9d0dbf45) or under `eval_r0dev_20261201/` (b0_prefill32, b1_free256, b1_prefill32, live_logs, s2parent_5529a5a3, setup_check, v11_9d0dbf45). In the workspace, the only name containing "v12" under `reports/` and `logs/gate_v2/` is `reports/receipt_s2_v12_prep.md`, another lane's Stage-2 preparation receipt, which this lane did not open. No reading of the new Stage-2 checkpoint (job 178405, export expected about 14:10) or of v1.2b existed when this record became final, and none was read.
