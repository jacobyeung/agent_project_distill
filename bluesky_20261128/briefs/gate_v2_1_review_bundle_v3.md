# Read-only review: gate v2.1 addendum and its tooling, final version (everything you need is in this message)

You are an independent reviewer from a different model family. Answer from the material below; use the Read tool only
if something you need is missing (paths are relative to /scratch/jjyeung/orch_home_distill/bluesky_20261128/). Write
nothing and run nothing. Do not open anything whose name contains `v12` or lives under `s2_v12_lm`.

## Situation
A model checkpoint (v1.1, weights sha 9d0dbf45) missed its question-answering goal because of gaps in its QA training rows.
Both of its last two training stages are being redone on rebuilt rows. The result, v1.2b, becomes the single checkpoint
that robot-manipulation and navigation fine-tunes start from, so it is sealed only if it passes a gate written down before
any candidate existed (design sections 5.4-5.6, excerpted below). The gate tooling was built and run on three reference
models: v1.1, its Stage-2 parent (5529a5a3) and the plain backbone B0 (receipt sections 3 and 6, excerpted below). The
reference readings exposed three problems: (1) geometry tolerances are about one training run's movement (read as a
candidate, v1.1's own parent fails K1 delta1 by 0.00522 against a 0.005 tolerance); (2) per-family non-regression
against v1.1 may penalise the loss of a label shortcut that the rebuilt rows remove, and the per-family margins (2-4
points) are about the size of the parent-to-v1.1 differences; (3) the outcome table assumed only Stage-3 was redone.
The addendum (below) amends the gate; new tooling sits beside the old files with `_v2_1` in the name (diff below).
Placeholders in capitals in the addendum (CROSSCHECK_SECTION and TIMELINE_SECTION) are filled after this review.
One geometry re-run (Orchard job 178443, the parent) was preempted and not resubmitted; the addendum says so. Section 9 records two earlier reads by another model and what changed after them; judge the current text and code on their own.

## Rules the amendments had to follow
- Every change must be justified from the design's purpose, from the reference models' readings, or from measurement
  noise. No change may depend on, or be chosen in anticipation of, how the candidate is expected to score. Each
  amendment must state what it makes easier to pass and what it makes harder.
- No reading of the new Stage-2 checkpoint or of v1.2b may exist or be looked at before the addendum is final.
- R0-dev is read once per candidate, nothing tuned on it; the six evaluation benchmarks are not touched.

## Question
Does any amendment make the gate easier to pass in a way not justified by measurement noise or by the design's purpose,
and does the code implement the addendum exactly? Check in particular: the A1 allowance min(max(tol, 2 SE), 2 tol) and
its bootstrap and validity rules; the A2 two-floor rule min(max(m, 2 SE), 9) against v1.1 and B0 and the room-size
exemption from the B0 floor; the A4.6 counting statistic; the A3 outcome mapping including PENDING/INVALID; whether any number in the
addendum disagrees with the code or the test outputs; and any way the amended gate could now pass a damaged checkpoint or
fail a healthy one that the addendum does not acknowledge.

## Answer format (at most 40 lines, plain text; answer from this message alone, without tool calls)
Line 1: `VERDICT: OK` or `VERDICT: ISSUES`.
Then one line per amendment (A1, A2, A3, A4, A5): `A<n>: justified | not justified | partly` and one sentence why.
Then numbered findings, most serious first, each with severity (BLOCKING or MINOR), the file and line, what is wrong and
the smallest fix. Report only what is still wrong in this version. Do not restate the addendum.

======================================================================
# MATERIAL 1: the addendum (reports/design_s3_redo_v2_1_gate_addendum.md)
     1	# Gate v2.1: addendum to the v1.2b seal gate (amends `reports/design_s3_redo_v2.md` §5.4–5.6)
     2	
     3	Lane `spatial_v2_v11/gate_v2_1_addendum`, trinity-2-18, 2026-12-01, started 08:31 ET. Status: see §10 (final time and the statement on candidate readings).
     4	Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. "Design" is `reports/design_s3_redo_v2.md`; "receipt" is `reports/receipt_gate_v2_tooling.md`.
     5	
     6	**Scope.** This record changes T4(ii), T4(iii) and the outcome table, adds one T3 statistic, and rules on the receipt's 14 readings. Everything else in design §4–5 stands, including T4(i) (+1.0 macro over v1.1), every T3 band, T4(iv) and the flag. Design 264 says thresholds "are not revised afterwards" once reference readings land; for the changes listed here, and only these, this record supersedes that clause, under the orchestrator's conditions: each change is fixed before any candidate reading exists, and each rests on the design's purpose, the reference readings or measurement noise, never on how a candidate is expected to score. Rule tags (**A1.1** and so on) are the anchors that the v2.1 code cites.
     7	
     8	**Conduct.** Only reference readings were used: v1.1 `9d0dbf45`, the old Stage-2 parent `5529a5a3` and B0 `b0_prefill32`. No reading of the new Stage-2 checkpoint (job 178405) or of v1.2b existed or was opened (§10). R0-dev was not re-read for any candidate; the six evaluation benchmarks were not touched; no question was answered or graded by this lane. No existing file was edited and nothing was deleted.
     9	
    10	## 0. Decisions
    11	| Proposal | Decision | Main reason |
    12	|---|---|---|
    13	| A1 geometry: fail only beyond the tolerance and 2 SE | **Adopted and tightened**: the allowance is capped at twice the tolerance; per-unit values are required, must cover the same units as v1.1's and must reproduce the reported values | The parent's K1 delta1 deficit (0.0052) is 1.6 SE of a 53-clip paired difference; the cap and the validity rules stop a candidate from earning an allowance by scatter or by missing data |
    14	| A2 per-family: floor at B0 − m instead of v1.1 − m | **Changed**: two floors, v1.1 and B0, each with allowance min(max(m, 2 SE), 9); room size keeps only the v1.1 floor | On R0-dev, reweighting v1.1's lettered families by gold class moves them by at most 0.82 points, so a label prior explains little of v1.1's lead; B0's direction floors sit near chance; the misfire the references show is noise (v2 fails a healthy candidate on some family 63–84% of the time) |
    15	| A3 outcomes: three outcomes | **Adopted**, with rules for pending, invalid and re-run checks | Both stages are redone, so no fallback run exists |
    16	| A4 the 14 readings | **12 confirmed; 8 and 9 replaced by A3; reading 6 confirmed with one new statistic (A4.6)** | A model answering 0 on up to 171 of 385 counting items passes T3(a) as written |
    17	| Slot margin | **Unchanged** (A5) | 2.0 pp is 2.4 paired SE |
    18	
    19	## 1. What the reference readings show
    20	### 1.1 Geometry noise
    21	fast_eval's K1 overall metrics are means over the 53 clips (`eval_stage1a._aggregate_metrics`), and `geom_k1_heldout.json` already saves every clip. Hab90's are means over 20 episodes of per-episode rows (`fast_eval.py`:577–616) that fast_eval does not save; the v2.1 wrapper (A1.5) records them.
    22	
    23	Paired per-unit differences, old parent − v1.1 (bootstrap SE, 10,000 resamples, seed 20261201; "worse by" is signed so that positive means worse):
    24	
    25	| Metric | parent − v1.1 | SE (n) | v2 tolerance | worse by / SE |
    26	|---|---:|---:|---:|---:|
    27	| K1 rot_med (°) | +0.2140 | 0.1550 (53 clips) | 0.5 | 1.4 |
    28	| K1 absrel | +0.00316 | 0.00113 (53) | 0.005 | 2.8 |
    29	| K1 delta1 | −0.00522 | 0.00320 (53) | 0.005 | 1.6 |
    30	| Hab90 fovfix absrel | −0.00097 | not measured | 0.005 | (parent better) |
    31	| Hab90 fovfix delta1 | +0.00408 | not measured | 0.005 | (parent better) |
    32	
    33	Differences are taken on unrounded values (the receipt's +0.00315 for absrel is the difference of rounded values). The K1 delta1 difference has a 95% interval of about [−0.0125, +0.0001]; its per-clip median is −0.0003, and the 13 ScanNet++ clips carry most of it (mean −0.011). Run-to-run: v1.1's v2.1 re-run (job 178441, orchard-community-2) reproduces its v2 reading (job 178395, community-3) exactly, all 53 clips identical in rot_med, absrel and delta1 and every Hab90 raw and fovfix value identical; only latency moves (p95 145.9 against 153.8 ms). The evaluation therefore adds no noise of its own; what remains is clip sampling, which A1 measures, and training-run variation, which no reading here measures. The parent's re-run (job 178443) was preempted after 83 s, before it wrote anything; under this lane's limit of two jobs it was not resubmitted, so the parent's Hab90 per-episode values and the paired Hab90 SE of the reference pair do not exist. Across v1.1's 20 episodes the fovfix values spread widely (standard deviation 0.074 in absrel and 0.22 in delta1), so a paired Hab90 SE stays below the tolerance only if a candidate's per-episode values track v1.1's very closely; otherwise the allowance sits at its cap of 0.010.
    34	
    35	### 1.2 R0-dev per family
    36	Registry scores (reading 10) and bootstrap SEs of paired per-item differences (seed 20261201):
    37	
    38	| Family | n | m | v1.1 | old parent | B0 | v1.1 − B0 (SE) | parent − v1.1 (SE) |
    39	|---|---:|---:|---:|---:|---:|---:|---:|
    40	| Appearance order | 246 | 3 | 52.44 | 54.06 | 50.00 | +2.44 (3.44) | +1.63 (1.72) |
    41	| Absolute distance | 290 | 2 | 35.86 | 33.45 | 34.59 | +1.28 (2.51) | −2.41 (2.25) |
    42	| Counting | 385 | 2 | 15.27 | 15.69 | 37.95 | −22.68 (2.78) | +0.42 (0.89) |
    43	| Direction easy | 192 | 3 | 61.46 | 59.90 | 55.73 | +5.73 (5.19) | −1.56 (3.15) |
    44	| Direction hard | 192 | 3 | 43.23 | 40.10 | 30.73 | +12.50 (4.28) | −3.12 (3.02) |
    45	| Direction medium | 194 | 3 | 58.25 | 60.31 | 40.72 | +17.53 (4.70) | +2.06 (2.74) |
    46	| Relative distance | 279 | 2 | 58.78 | 57.35 | 53.05 | +5.73 (2.66) | −1.43 (2.02) |
    47	| Object size | 293 | 2 | 46.93 | 45.32 | 50.65 | −3.72 (2.49) | −1.60 (1.32) |
    48	| Room size | 98 | 4 | 30.20 | 33.37 | 46.12 | −15.92 (3.98) | +3.16 (2.47) |
    49	
    50	Items come from 98 rooms. A bootstrap over rooms instead of items changes these SEs by a factor of 0.91–1.10, so the item-level SEs are close; where clustering raises the SE, a healthy candidate fails a family slightly more often than §1.3 states.
    51	
    52	**Label-balanced accuracy** (the mean over gold option texts, or gold letters, of the per-class accuracy, from the stored per-item scores) weights every gold class equally, so its gap to the raw score shows how much a score depends on the classes R0-dev over-represents, the channel through which an answer prior pays off:
    53	
    54	| Family | v1.1 raw / balanced | B0 raw / balanced | B0 on its weakest classes |
    55	|---|---|---|---|
    56	| Direction easy | 61.46 / 61.16 | 55.73 / 55.57 | right 50.5% |
    57	| Direction medium | 58.25 / 58.40 | 40.72 / 38.28 | back 1.8% |
    58	| Direction hard | 43.23 / 42.41 | 30.73 / 28.88 | back-left 2.3%, back-right 0.0% |
    59	| Appearance order | 52.44 / 51.81 | 50.00 / 49.37 | D 28.6% |
    60	| Relative distance | 58.78 / 58.37 | 53.05 / 52.79 | C 43.1% |
    61	
    62	Equal class weighting moves v1.1's lettered scores by at most 0.82 points, and v1.1 leads B0 in direction by +5.6, +20.1 and +13.5 balanced points. So little of v1.1's score rides on R0-dev's class mix; this does not rule out shortcuts that work through other channels. B0's direction scores are prior-driven: it answers front-left or front-right on 98.4% of hard items and "back" on 1.0% of medium items.
    63	
    64	### 1.3 How often a per-family rule fails a healthy checkpoint
    65	Healthy here means a candidate whose true family scores equal max(v1.1, B0) in the eight covered families and v1.1 in room size, that is, one that keeps v1.1's skills and repairs counting and object size to the backbone. The chance that it fails at least one gated floor (normal approximation, families independent, both floors, SEs of §1.2):
    66	
    67	| Allowance | Candidate scatters like the parent does from v1.1 | Like B0 does from v1.1 |
    68	|---|---:|---:|
    69	| v2: a = m, v1.1 floor only | **63%** | **84%** |
    70	| v2.1: a = min(max(m, 2 SE), 9), both floors | 20% | 22% |
    71	| no cap: a = max(m, 2 SE) | 20% | 20% |
    72	| cap at 2m: a = min(max(m, 2 SE), 2m) | 30% | 50% |
    73	
    74	With room-clustered SEs (×1.10) the v2.1 rates are 29% and 31%. The parent itself fails v2 on absolute distance (−2.41, 1.1 SE) and direction hard (−3.12, 1.0 SE). The design sized m from same-weights movement between environments (design 373); that leaves out the item-sampling noise of comparing two different checkpoints, which is 1–5 points here.
    75	
    76	### 1.4 Slot noise
    77	On the 1,000-item subset, the paired SE of the difference of two drops (parent − v1.1: −0.41 pp) is 0.84 pp; each drop alone has an analytic SE of 0.62–0.69 (the receipt's 0.70 for v1.1 is a bootstrap).
    78	
    79	## 2. A1: geometry (T4(iii))
    80	**A1.1** For each gated metric k (K1 rot_med °, K1 absrel, K1 delta1, Hab90 fovfix absrel, Hab90 fovfix delta1) with worse-sign s_k (+1, +1, −1, +1, −1) and tolerance tol_k (0.5°, 0.005, 0.005, 0.005, 0.005, read from `eval_g3_gate.py`:48–57 as before):
    81	- w_k = s_k · (candidate_k − v1.1_k), on the reported values (as v2);
    82	- d_{k,u} = s_k · (candidate_{k,u} − v1.1_{k,u}) for every unit u (K1: clips matched by `capture_id`; Hab90: episodes matched by `episode_id`);
    83	- SE_k = the standard deviation (ddof 1) of the means of 10,000 bootstrap resamples of {d_{k,u}} (units drawn with replacement; `numpy.random.default_rng(20261201)`, a fresh generator per metric);
    84	- allowance a_k = min(max(tol_k, 2 · SE_k), 2 · tol_k);
    85	- metric k **fails iff w_k − a_k > 1e-12**; T4(iii) fails iff any metric fails.
    86	Equivalently: a metric fails iff it is worse than v1.1 by more than its tolerance and by more than 2 SE, or by more than twice its tolerance.
    87	
    88	**A1.2** The cap (2 · tol_k) is part of the rule: an observed regression above twice the tolerance fails whatever its SE.
    89	
    90	**A1.3** Validity. Both gated arms must carry per-unit values for every metric (K1 `per_clip` in `geom_k1_heldout.json`; Hab90 rows in `geom_hab90_per_episode.json`), 53 clips and 20 episodes, string clip ids and integer episode ids without duplicates, numeric metric fields (NaN allowed), the same unit ids, and the same units with finite values for each metric; each arm's per-unit values must reproduce its reported values (K1: mean of finite per-clip values within 1e-9; Hab90: nanmean rounded to 5 decimals, exactly). One exception is a failure, not a validity problem: a candidate with no finite value on a unit where v1.1 has one FAILS that metric, because a held-out clip or episode the model cannot handle is damage. Anything else, including an unreadable or malformed file, makes T4(iii) INVALID, and an INVALID verdict file is still written. The parent is reported only: its read errors are notes.
    91	
    92	**A1.4** Missing per-unit values are INVALID, not a fallback: re-run the geometry job once with the v2.1 body under a new label (A3.2). Only if that re-run also fails to produce the Hab90 per-episode values may the verdict be recomputed with `--fallback-tolerance-only` (`FALLBACK_TOLERANCE_ONLY=1` in `gate_verdict_v2_1.sh`), which judges each Hab90 metric by its tolerance alone (a_k = tol_k, the v2 rule): the fallback never grants an allowance that was not measured. Missing K1 per-clip values stay INVALID, because without them the clip coverage cannot be checked. The verdict records the fallback, and the read-out prints it.
    93	
    94	**A1.5** Job change, no evaluation-code change: `stage/gate_v2/gate_job_body_v2_1.sh` runs the Hab90 pass through `fast_eval_perunit.py` (written by the job body), which calls `spatial_v2.fast_eval.main()` with the same arguments, records each `_compute_depth_metrics_np` row that `eval_habitat_e0_fov` averages, checks that the recorded rows reproduce the receipt exactly, and saves them; it exits 1 otherwise. K1 is called exactly as before. Outputs go to `gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/<label>/geom_v2_1/`. `submit_gate_v2_1.sh` refuses a label whose output prefix holds any object or cannot be listed, and reserves `<label>/<kind>` atomically (`logs/gate_v2/reservations_v2_1/`) before submitting. Only a `geom_compare_v2_1.py` verdict (kind `gate_v2_1_geom_verdict`) counts for T4(iii).
    95	
    96	**A1.6** v1.1's geometry reference is pinned to its v2.1 re-run, job 178441 (`gate_v2/v11_9d0dbf45/geom_v2_1/`); `gate_verdict_v2_1.sh` never substitutes the v2 reading.
    97	
    98	**Reason.** T4(iii) exists so that downstream fine-tunes do not start from weaker geometry than v1.1's (design 388). A non-regression rule must not fail a candidate for a difference it cannot tell from clip sampling. The v2 rule had no noise term; on K1 delta1 its tolerance is 1.6 SE, so a candidate of the same quality as v1.1 that scatters like the parent fails that metric alone about 6% of the time, and more at larger scatter.
    99	
   100	**Easier / harder.** Easier: a regression above the tolerance but within 2 SE (and within 2 × tolerance) now passes. Harder: T4(iii) is INVALID without complete per-unit values that match v1.1's coverage and reproduce the reported values (v2 had no such requirement), and the cap fails any observed regression above 2 × tolerance however noisy, which the uncapped proposal would not. A1 relaxes nothing outside measurement noise. The bootstrap protects the mean over the sampled clips and episodes, not each subgroup: a repeatable loss of 0.08 on two of the 20 Hab90 episodes and none elsewhere is a mean loss of 0.008 and passes under the 0.010 cap.
   101	
   102	**On the references** (`logs/gate_v2/v2_1_tests/20261201T162552Z/`, tests G1–G4 and S1–S7):
   103	
   104	| Test | Candidate against reference | K1 worse by (allowance): rot_med / absrel / delta1 | Hab90 fovfix worse by (allowance): absrel / delta1 | v2.1 | v2 |
   105	|---|---|---|---|---|---|
   106	| G1 | old parent (job 178400) against v1.1 (178395) | +0.214° (0.5) / +0.00316 (0.005) / **+0.00522 (0.0064)** | −0.00097 / −0.00408 (no per-episode values) | INVALID by default (G1); PASS with `--fallback-tolerance-only` (G1f) | FAIL (K1 delta1) |
   107	| G2 | old parent re-run (178443) against v1.1 re-run (178441) | not run: job 178443 was preempted | | | |
   108	| G3 | v1.1 re-run (178441) against v1.1 (178395), with `--fallback-tolerance-only` (the v2 run has no per-episode values); G3b: the re-run against itself, default rule | 0 / 0 / 0 (every clip identical) | 0 / 0 | PASS | PASS |
   109	| S1 | SYNTHETIC: v1.1 with K1 delta1 lowered 0.006 on every clip | delta1 +0.0060 (SE 0, so 0.005) | 0 / 0 | **FAIL** | FAIL |
   110	| S2 | SYNTHETIC: old parent (v2 run, `--fallback-tolerance-only`) with K1 delta1 lowered a further 0.0015 | delta1 +0.00672 (0.0064) | as G1 | **FAIL** | FAIL |
   111	| S3 | SYNTHETIC: old parent (v2 run, `--fallback-tolerance-only`) with K1 delta1 lowered a further 0.005 | delta1 +0.0102 (0.0064) | as G1 | **FAIL** | FAIL |
   112	| S4 | SYNTHETIC: v1.1 with one clip id changed | — | — | **INVALID** | PASS |
   113	| S5 | SYNTHETIC: v1.1 with K1 delta1 lowered 0.012 and ±0.06 alternating per clip (SE 0.0082) | delta1 +0.0109 (2 SE = 0.0164, capped at 0.010) | 0 / 0 | **FAIL** (cap) | FAIL |
   114	| S6 | SYNTHETIC: v1.1 with K1 delta1 set to NaN on one clip | coverage loss on 1 clip | 0 / 0 | **FAIL** (A1.3) | PASS (+0.0009) |
   115	| S7 | SYNTHETIC: v1.1 with one Hab90 episode id written as 7.5 | — | malformed id | **INVALID** (A1.3) | PASS |
   116	
   117	**Smallest damage it catches** (a true, uniform regression; SE at the parent's scatter; "always fails" refers to an observed regression):
   118	
   119	| Metric (v1.1 value) | SE at the parent's scatter | Allowance | Caught half the time at | Caught 97.7% of the time at | v2, same two columns | An observed regression always fails above |
   120	|---|---:|---:|---:|---:|---:|---:|
   121	| K1 rot_med (9.06°) | 0.155° | 0.50° | 0.50° | 0.81° | 0.50° / 0.81° | 1.0° |
   122	| K1 absrel (0.1142) | 0.00113 | 0.0050 | 0.0050 | 0.0073 | 0.0050 / 0.0073 | 0.010 |
   123	| K1 delta1 (0.8948) | 0.0032 | 0.0064 | 0.0064 | 0.0128 | 0.0050 / 0.0114 | 0.010 |
   124	| Hab90 fovfix absrel (0.2176) | not measured (§1.1) | 0.005–0.010 | 0.005–0.010 | — | 0.005 / — | 0.010 |
   125	| Hab90 fovfix delta1 (0.6490) | not measured (§1.1) | 0.005–0.010 | 0.005–0.010 | — | 0.005 / — | 0.010 |
   126	
   127	At the parent's scatter A1 costs detection power only on K1 delta1, whose half-way point moves from 0.0050 to 0.0064; on Hab90 the cost could not be measured, and the cap bounds it at a doubling of the tolerance. A candidate that scatters more than the parent earns a larger allowance, up to the cap. Two guarantees hold whatever the scatter: an observed regression above twice the tolerance fails, and a regression within the tolerance passes, as under v2. Judgment on downstream: the old parent's K1 delta1 loss (0.0052, the size of one Stage-3 run's movement) passes, as it should for a difference of 1.6 SE; at the parent's scatter a uniform loss of twice that (0.0104) is caught 89% of the time and one of 0.0128 97.7%. Nothing on 53 clips can certify parity below about 0.006 delta1 (one paired SE is 0.0032), so the v2 tolerance of 0.005 never had the resolution its wording implied. The fine-tunes are protected against losses of about two Stage-3 runs' movement or more, and with certainty against an observed loss above 0.010 delta1 (1.1% of v1.1's 0.895).
   128	
   129	## 3. A2: per-family non-regression (T4(ii))
   130	**A2.1** v1.1 floor, all nine families: D_f^V = cand_f − v11_f ≥ −a_f^V.
   131	
   132	**A2.2** a_f^R = min(max(m_f, 2 · SE_f^R), 9) for reference R. cand_f, v11_f and b0_f are the registry's per-category scores (`eval_7bench_qa.aggregate`, 4 decimals; reading 10); m_f = ceil(3.7 · √(80 / n_f)), as in design 365–371; SE_f^R is the standard deviation (ddof 1) of the means of 10,000 bootstrap resamples of the paired per-item differences 100 · (score_cand,i − score_R,i) over the family's n_f items (an unparsed answer scores 0; `numpy.random.default_rng(20261201)`, a fresh generator per family and reference). The cap of 9 points is the whole gain T4(i) requires (1.0 macro point over nine families, design 362): no single family may lose more than that, whatever its SE. Comparisons round D + a to 9 decimals, as reading 8 does for bands (float representation only).
   133	
   134	**A2.3** B0 floor, the eight families E05 v3n trains (all but room size): D_f^B = cand_f − b0_f ≥ −a_f^B. B0 is `b0_prefill32` (identity `017d6fcd…`, reading 14), and its predictions are required. Room size: D^B is printed, not gated.
   135	
   136	**A2.4** T4(i) is unchanged: registry macro candidate − v1.1 ≥ +1.0. Its paired SE (√(Σ_f (SE_f^V)²) / 9; 0.76 for the parent) is printed, not gated. T4(ii) passes iff every gated floor holds; each family's change against v1.1 and against B0 is printed with its SE.
   137	
   138	**Reason.**
   139	- *The v1.1 floor stays.* The proposal rests on v1.1's family scores being inflated by the label skew that E05 v3n removes. On R0-dev, reweighting the gold classes moves v1.1's lettered scores by at most 0.82 points (§1.2), well inside every margin, and v1.1's direction lead over B0 survives reweighting. A floor at B0 − m alone would sit 2.7–4.4 points above chance on the three direction families (52.73, 37.72 and 27.73 against 50, 33.3 and 25): B0 itself, read as a candidate, passes the proposed rule on every family although it is 12.5 and 17.5 points below v1.1 on direction hard and medium. The design's purpose for T4(ii), blocking "a seal that fixes counting while another skill regresses" (design 374), needs the v1.1 floor.
   140	- *The B0 floor is added (the orchestrator's point).* The checkpoint must be no worse than its backbone on any skill the rebuilt rows train. v1.1 is 22.7 points below B0 on counting and 3.7 on object size, so the B0 floor is what demands that the redo repair counting scores, not only the answer distribution T3 checks.
   141	- *The allowance is the measurement's own noise.* Per-family paired SEs between two checkpoints are 0.9–5.2 points against margins of 2–4 (§1.2). With a = max(m, 2 SE) a healthy candidate fails some floor about 20% of the time instead of 63–84% (§1.3).
   142	- *The cap is the design's own effect size.* 9 points is the whole required macro gain. A tighter cap at 2m would fail a healthy candidate 30–50% of the time (§1.3).
   143	- *Room size has no B0 floor.* E05 v3n has no room rows (design §3.2; T3(c) exempts it). v1.1 is 15.9 points (4.0 SE) below B0 because Stage-2 and Stage-3 shrank its room-size scale (R0-dev predicted median: B0 14.0, old parent 11.7, v1.1 10.4 m²; gold 19.2); a B0 floor there would gate a deficit the training data does not address. The v1.1 floor keeps "no worse than now".
   144	
   145	**Easier / harder.** Floors, illustrated with the reference pairs' SEs (the real floors use the candidate's own SEs):
   146	
   147	| Family | v2 floor | v2.1 v1.1 floor (parent-like SE) | v2.1 B0 floor (SE as v1.1 vs B0) | Binding v2.1 floor | Change |
   148	|---|---:|---:|---:|---:|---:|
   149	| Appearance order | 49.44 | 49.00 | 43.13 | 49.00 | easier 0.44 |
   150	| Absolute distance | 33.86 | 31.37 | 29.57 | 31.37 | easier 2.49 |
   151	| Counting | 13.27 | 13.27 | 32.40 | 32.40 | **harder 19.13** |
   152	| Direction easy | 58.46 | 55.15 | 46.73 | 55.15 | easier 3.31 |
   153	| Direction hard | 40.23 | 37.19 | 22.17 | 37.19 | easier 3.04 |
   154	| Direction medium | 55.25 | 52.77 | 31.72 | 52.77 | easier 2.48 |
   155	| Relative distance | 56.78 | 54.74 | 47.74 | 54.74 | easier 2.04 |
   156	| Object size | 44.93 | 44.29 | 45.68 | 45.68 | **harder 0.75** |
   157	| Room size | 26.20 | 25.26 | printed only | 25.26 | easier 0.94 |
   158	
   159	Easier: seven families by 0.4–3.3 points, each within 2 SE. Harder: counting by 19 points and object size by 0.8, the two families where v1.1 sits below B0. Under the proposal as written the counting floor would be 35.95 and direction hard's 27.73.
   160	
   161	**On the references** (T4(ii) only; full outputs in §7):
   162	
   163	| Candidate | v2 | Proposal as written (B0 − m) | v2.1 |
   164	|---|---|---|---|
   165	| v1.1 | PASS | FAIL: counting, object size | FAIL: counting (B0 floor); object size −3.72 passes on its 4.97 allowance |
   166	| Old parent | FAIL: absolute distance, direction hard (noise, about 1 SE) | FAIL: counting, object size | FAIL: counting, object size (B0 floor); the two noise failures pass |
   167	| B0 | FAIL: direction easy, hard, medium; relative distance | PASS (trivially) | FAIL: direction hard, direction medium, relative distance (v1.1 floor); direction easy −5.73 passes on its 9.0 allowance |
   168	
   169	**The trade, stated.** The allowance lets a family lose up to about 2 SE without failing. On direction medium an 8-point loss is caught 82% of the time if the candidate scatters like the parent (SE 2.7) but only 42% if it scatters like B0 (SE 4.7); v2 catches it 97% and 86% of the time, and a 2m cap 82% and 66%. On direction easy (192 two-option items), chance lies only 11.5 points below v1.1, so a collapse to chance is caught 69% of the time at B0-like scatter (v2: 95%), while v2 fails a healthy candidate on that family 17% (parent-like SE) to 28% (B0-like SE) of the time against v2.1's 2.3% to 4.1%; collapses on the other lettered families are caught 97–100% of the time. This record accepts those losses of power: at these item counts, any fixed bound that catches them reliably fails a healthy candidate on some family 30–84% of the time, while T4(i) still makes the candidate repay any family loss with gains elsewhere and the 9-point cap fails any larger loss outright. Whether an undetected loss of that size matters for the manipulation and navigation fine-tunes is not measurable here; the per-family changes and SEs are printed for the orchestrator.
   170	
   171	## 4. A3: outcomes (both stages redone)
   172	**A3.1**
   173	| Outcome | Condition | Action |
   174	|---|---|---|
   175	| **1 SEAL** | T3 (with A4.6), T4(i), T4(ii) (A2), T4(iii) (A1) and T4(iv) all PASS, each verdict bound to the candidate's weights sha | Seal v1.2b. Downstream fine-tunes start from it. The six benchmarks are read once |
   176	| **2 DO NOT SEAL: geometry or slot** | T4(iii) or T4(iv) FAILS, whatever else fails | Do not seal. v1.1 stays the reference checkpoint downstream starts from unless the orchestrator rules otherwise. Diagnose the geometry or slot regression. No automatic retraining |
   177	| **3 DO NOT SEAL: habit or score** | T3, T4(i) or T4(ii) FAILS, and neither T4(iii) nor T4(iv) fails | Do not seal. Diagnose. No further automatic retraining: both stages are already redone. v1.1 stays the reference checkpoint unless the orchestrator rules otherwise |
   178	
   179	**A3.2** A PENDING or INVALID check blocks outcome 1. With no FAIL anywhere, the outcome is PENDING. Only a missing or INVALID geometry or slot check may be re-run, once, under a new label (`<label>_r2`); a valid FAIL stands and is never re-run. `submit_gate_v2_1.sh` records every attempt under the weights sha and refuses a third (`logs/gate_v2/reservations_v2_1/sha_<sha16>__<kind>/`), and `gate_verdict_v2_1.sh` prints the attempts and takes the geometry and slot labels separately, so the re-run combines with the other check's original result. Re-running cannot turn a valid result around: both evaluations are deterministic on this stack (G3–G4: every clip and Hab90 value identical across jobs and nodes; receipt §3: identical slot-job and R0-dev answers). With a habit or score FAIL, "do not seal" is already final; a later geometry or slot FAIL moves the category to 2. If the candidate's R0-dev predictions cannot be fetched or fail their identity check, the read-out decides on T4(iii)/(iv) alone: a FAIL there is outcome 2, anything else PENDING until the predictions are repaired (a completed R0-dev evaluation is never repeated, design 261).
   180	
   181	**A3.3** The flag (R0-dev micro − B0 < +3.0, design 400) and the old parent's same-direction T3 failures (the former row-2 criterion) are printed and trigger nothing.
   182	
   183	The design's "Also redo Stage-2's language stream" row and the whole "Under X" column no longer apply and are removed; under Y the design's own column already sent every failure to "stop and rethink". A3 changes no check, only actions: it makes the no-retraining consequence explicit and names v1.1 as the reference while v1.2b is unsealed. It settles readings 8 and 9.
   184	
   185	## 5. A4: the receipt's 14 readings
   186	| # | Reading applied | Ruling | Why |
   187	|---|---|---|---|
   188	| 1 | Slot subset hashes the manifest qid `r0_dev:r0_<hex>` | Confirmed | It is the key every prediction row carries, and v1.1's reference drop was read on that subset |
   189	| 2 | Shares use the family's items as denominator; parsed-only printed | Confirmed | An unparsed answer lowers every share, which can pull an over-represented share under its upper bound; A4.6 now counts unparsed counting answers against the 15% limit |
   190	| 3 | "Lettered answers" = the 1,103 lettered items | Confirmed | Same denominator as reading 2; both rates printed |
   191	| 4 | Out-of-range letter = a whole answer segment that is one letter beyond the options | Confirmed | The scorer cannot report one; anything looser would count prose as letters |
   192	| 5 | Letter centers are the printed 30.8/30.8/22.1/16.3 | Confirmed | The design printed them; the exact rates differ by ≤0.05 pp and a BOUNDARY NOTE shows any case they decide |
   193	| 6 | Strata x = 1, x = 2, 3 ≤ x ≤ 4, x ≥ 5; others "outside" | Confirmed, **plus A4.6** | See below |
   194	| 7 | A median with no parsed answer FAILS without a direction | Confirmed | A model that never answers must not pass |
   195	| 8 | Row 2 vs row 3 by the same-direction criterion | **Replaced by A3** | Under Y both rows mean "do not seal; diagnose"; the criterion is printed as a diagnostic |
   196	| 9 | Precedence of rows 2–5 | **Replaced by A3** | A3.1–A3.2 define precedence, pending states and re-runs |
   197	| 10 | Registry rounding for T4(i)/(ii); unrounded printed | Confirmed | Design 362 names the registry; A2 differences use it too |
   198	| 11 | Decimal inequality with 1e-12 float slack; cohort validity | Confirmed | Extended by A1.3 |
   199	| 12 | "Score drop" = item mean of clean minus shuffled | Confirmed | It is what `eval_g3_gate.py` reports and what v1.1's reference used |
   200	| 13 | Empty dev_twins file for the slot job | Confirmed | It keeps the job to the 1,000 R0-dev items |
   201	| 14 | B0 = `b0_prefill32` | Confirmed | It is the only B0 R0-dev reading; under A2 it also sets the B0 floors |
   202	
   203	**A4.6** New T3(a) statistic: the share of the 385 counting items whose answer falls in no stratum (parsed outside {1}, {2}, {3–4}, ≥5, which means 0, a negative number or a non-integer below 5 outside [3, 4]; or unparsed) must be **≤ 15.0%**. Source: design 324's rule (within ±15 pp of the gold share) applied to the complement of the four strata, whose gold share is 0.0% (R0-dev's gold counts are integers ≥ 2; design 246's shares sum to 100%). No model output enters it. Why: without it T3(a) admits up to 171 of the 385 answers (44.4%) outside every stratum, because the four lower bounds need only 214 answers in strata; a model answering 0 on 40% of items passes. On the references: v1.1 0.0%, parent 0.8% (three answers of 0), B0 8.1% (31 answers of 0), so all pass and no reference verdict changes. At the boundary, 57 such answers pass (14.8%) and 58 fail (15.1%). It only makes T3 harder.
   204	
   205	## 6. A5: slot margin (T4(iv), unchanged)
   206	The 2.0 pp margin is 2.4 standard errors of the paired difference of two drops (§1.4), so, in a normal approximation at the parent's paired SE, a candidate whose true drop equals v1.1's fails less than 1% of the time. The check fails only when shuffling the slots raises the score by more than 0.28 pp: a model whose answers ignore the slots has a drop of exactly 0 and always passes. A smaller margin would fail healthy checkpoints, and v1.1's own slot use (1.72 pp, SE 0.69) is too small to support a sharper non-regression; design 533–534 already forbids any sentence that the answers use the slots.
   207	
   208	### Not changed, noted (misfires the references show that this record leaves alone)
   209	- **T3(d) object size.** v1.1 passes T3(d) at the edge (median 27.8 cm against the 26 cm lower bound; its <25 cm share, 18.4%, sits below gold), so T3(d) alone would not block a candidate that keeps v1.1's size habit. The A2 B0 floor is the remaining score check there (v1.1 −3.72 passes on its 4.97 allowance; the parent −5.32 fails). The bands stay: moving them now would fit them to v1.1's reading.
   210	- **T3(e) hard front share.** The parent fails by 0.1 item and v1.1 by 1.1 items (bound 71.3% of 192). A candidate with their tendency passes or fails by chance; the band is the design's ±15 pp, about 4 binomial SE, and stays.
   211	- **T4(i).** The +1.0 macro gain has a paired SE of 0.76 (parent-like) to 1.23 (B0-like), so a candidate whose true gain is exactly +1.0 passes about half the time. Unchanged, as directed.
   212	
   213	## 7. The amended gate on the reference models
   214	Outputs: `logs/gate_v2/v2_1_tests/20261201T162552Z/` (`SUMMARY.md` and one file per test; every test states the result it must produce, and the summary ends ALL_TESTS_PASS), produced by `stage/gate_v2/run_v2_1_reference_tests.sh`; unit tests of the A3 mapping (outcomes 1, 2, 3 and PENDING, with INVALID inputs), the A2.2 allowance function and the A4.6 boundary are in `stage/gate_v2/test_v2_1_units.py`; tests Q5–Q6 read out a candidate whose predictions are withheld (a geometry FAIL gives outcome 2; passing geometry and slot give PENDING); the end-to-end runs from GCS, with the parent as the candidate, are `logs/gate_v2/verdict_v2_1_s2parent_5529a5a3/20261201T155136Z/verdict.md` (default: T4(iii) INVALID for lack of Hab90 per-episode values, outcome 3) and `.../20261201T155201Z/verdict.md` (`FALLBACK_TOLERANCE_ONLY=1`: T4(iii) PASS, outcome 3).
   215	
   216	| Check | v1.1 read as the candidate | Old parent read as the candidate | B0 read as the candidate (QA parts only) |
   217	|---|---|---|---|
   218	| T3 (with A4.6) | FAIL: {2} and {3–4} below, ≥5 above, letter A above, letter C below, hard front above; no-stratum 0.0% passes | FAIL: the same six; no-stratum 0.8% passes | FAIL: {1} above, {2} below, letter B above, hard front above, medium "back" below; no-stratum 8.1% passes |
   219	| T4(i) | FAIL (+0.00) | FAIL (−0.32; SE 0.76) | FAIL (−0.32; SE 1.23) |
   220	| T4(ii) | FAIL: counting (B0 floor) | FAIL: counting, object size (B0 floor) | FAIL: direction hard, direction medium, relative distance (v1.1 floor) |
   221	| T4(iii) | PASS (its re-run against itself; against its v2 run every value is identical) | INVALID by default (its v2 reading has no Hab90 per-episode values); PASS with `--fallback-tolerance-only`: K1 delta1 +0.00522 within its 0.0064 allowance, Hab90 better than v1.1 | not applicable |
   222	| T4(iv) | PASS (1.72 ≥ −0.28) | PASS (1.31 ≥ −0.28) | not applicable |
   223	| **Outcome** | **3, do not seal: habit or score** | **3, do not seal: habit or score** | 3 (T4(iii)/(iv) not applicable) |
   224	| v2 outcome | provisional row 2 ("also redo Stage-2", X) | row 5 (T4(iii) on K1 delta1) | — |
   225	
   226	v1.1 still fails every habit check it failed before. The old parent now fails only on what it carries: the habits (T3), no gain (T4(i)), and the two families where those habits leave it below the backbone (counting and object size, T4(ii)); its K1 delta1 deficit, 1.6 SE, no longer fails, and neither do its two noise-sized family deficits.
   227	
   228	## 8. Running the gate on a new bundle
   229	```
   230	cd /scratch/jjyeung/orch_home_distill/bluesky_20261128
   231	bash stage/gate_v2/run_gate_jobs_v2_1.sh v12b_<sha8> <bundle GCS URI> <weights sha256> preempt
   232	#   geometry (v2.1 body, per-unit values) + slot: self-checking dry run, label reservation, submit, watchdog_v2_1
   233	#   status logs/gate_v2/watch_<jobid>_status.txt; outputs gs://.../gate_v2/v12b_<sha8>/{geom_v2_1,slot}/
   234	bash stage/gate_v2/gate_verdict_v2_1.sh v12b_<sha8> <weights sha256> <candidate R0-dev eval GCS dir> [geom_label] [slot_label]
   235	#   -> logs/gate_v2/verdict_v2_1_v12b_<sha8>/<UTC>/verdict.md : T4(iii) (A1), T4(iv), T3 (+A4.6), T4(i), T4(ii) (A2), flag, OUTCOME (A3)
   236	```
   237	The v2 scripts stay as they were; a v2 geometry verdict does not count under v2.1.
   238	
   239	## 9. Cross-check
   240	Requested: Gemini Neon, read-only, on the addendum and the diff of the tooling against the v2 files, asked whether any amendment makes the gate easier to pass in a way that measurement noise or the design's purpose does not justify, and whether the code implements the addendum exactly.
   241	
   242	**What ran.**
   243	- *Gemini Neon* (`gemini-agent --read-only --model gemini-4-neon --effort high`, lane `spatial_v2_v11/gate_v2_1_neon_read`, briefs `briefs/gate_v2_1_neon_read.md`, `briefs/gate_v2_1_review_bundle.md`, `briefs/gate_v2_1_review_bundle_final.md`). Attempts 1 (09:07–09:37 ET) and 2 (09:41–10:11) hit their 30-minute limit without a verdict: the API answered 503 "This model is currently experiencing high demand" and completed 1–12 calls per run (`/scratch/jjyeung/gemini_runs/gate_v2_1_20261201T140735Z`, `…T144050Z_neon2`). A Gemini Carbon fallback (09:41–10:11, lane `…/gate_v2_1_carbon_read`) timed out the same way. Attempt 3 (10:13–10:53), given everything in one message, stalled after seven calls. NEON4_RESULT
   244	- *OpenAI gpt-6.2-astra*, a third model family, as the fallback while Neon could not answer (`nv_agent.sh --read-only --model astra-6.2 --effort high`, served model attested, lane `spatial_v2_v11/gate_v2_1_astra_read`): on the first draft (10:13–10:17, `reports/review_gate_v2_1_astra.md`: `VERDICT: ISSUES`, 7 blocking and 8 minor findings) and on the revised version (10:43–10:47, `reports/review_gate_v2_1_astra_final.md`: `VERDICT: ISSUES`, 5 blocking and 6 minor; it judged A2, A4 and A5 justified and A1 and A3 partly).
   245	
   246	**What changed after the reads.**
   247	| Finding | Change |
   248	|---|---|
   249	| Missing per-unit values earned an unmeasured allowance without a re-run; a frozen SE could pass a uniform 0.006 loss | A1.4: missing values are INVALID; after one failed re-run the fallback judges Hab90 by tolerance alone; missing K1 values stay INVALID |
   250	| Same unit ids but different finite coverage; malformed or fractional ids | A1.3: same finite units required, candidate coverage loss FAILS, ids and fields schema-checked (tests S4, S6, S7) |
   251	| One label for geometry and slot; re-runs and overrides not bound to the weights | separate labels; at most two attempts per sha and kind, recorded and printed; A3.2 states which check may be re-run |
   252	| Absent files and transport errors looked alike; a listing error could select the v2 result | the verdict script stops on listing or download errors and uses the v2 output only when the v2.1 summary is confirmed absent |
   253	| Malformed inputs or unavailable QA predictions crashed the verdict | comparison scripts write INVALID verdicts; without QA predictions the read-out still decides outcome 2 on a geometry or slot FAIL (tests Q5, Q6) |
   254	| Labels claimed twice; partial outputs replaced | the submit wrapper refuses any object under the prefix or an indeterminate listing, and reserves labels atomically |
   255	| False-failure rates covered one floor; room clustering ignored | §1.3 recomputed for both floors against a stated healthy null; clustering measured (×0.91–1.10) |
   256	| Partial losses (8 points on one direction family) can pass | the 9-point cap (the whole T4(i) gain) and the stated trade in §3, with detection rates at both scatters |
   257	| Wording: guarantees, the balanced-accuracy claim, direction-easy numbers, the slot claim (a slot-blind model always passes), 171/385, rounding, design 264, subgroup damage | rewritten in §1–§6 |
   258	| Tests recorded rather than asserted results | every test states its expected result; the summary ends ALL_TESTS_PASS; a cap case (S5) and unit tests calling the production allowance function were added |
   259	
   260	**Rejected or partly adopted.** Astra asked for a 2m-style material-loss cap on the families; this record takes the 9-point cap instead, because a 2m cap fails a healthy candidate 30–50% of the time (§1.3), and states the trade. It asked to machine-check that a first attempt was INVALID before a second is allowed; the tooling caps and prints the attempts but leaves that check to the operator under A3.2, since both evaluations are deterministic and a re-run of a valid result reproduces it. It asked to model room clustering in the rule; the SEs stay item-level, because clustering changes them by at most 10% and a clustered SE would only widen the allowances.
   261	
   262	## 10. Time line and candidate readings
   263	TIMELINE_SECTION

======================================================================
# MATERIAL 2: design excerpts (reports/design_s3_redo_v2.md, with line numbers)
  228  ## 4. R0-dev: what the gate measures
  229  **Composition** [V, `stage/debug_s3_qa_gap/r0dev/out/qsets/R0_QUESTIONS_dev_f32.jsonl`, sha `b4e278f2…`]. 2,169 items on 98 ScanNet++ rooms (100 rooms are listed; two have no items).
  230  
  231  | Family | Items | Options |
  232  |---|---:|---|
  233  | Counting | 385 | numeric |
  234  | Object size | 293 | numeric |
  235  | Absolute distance | 290 | numeric |
  236  | Relative distance | 279 | 4 |
  237  | Appearance order | 246 | 4 |
  238  | Direction easy | 192 | 2 |
  239  | Direction medium | 194 | 3 |
  240  | Direction hard | 192 | 4 |
  241  | Room size | 98 | numeric |
  242  
  243  1,103 items are lettered.
  244  
  245  §5 uses only these composition facts:
  246  - **Counting:** gold shares 0.0% at 1, 54.0% at 2, 29.4% at 3–4, 16.6% at ≥5.
  247  - **Object size:** median 52 cm; 21.8% under 25 cm; 16.0% at or above 2 m.
  248  - **Absolute distance:** median 2.18 m.
  249  - **Room size:** median 19.2 m².
  250  - **Letters:** gold shares A/B/C/D are 32.0 / 30.2 / 22.1 / 15.7%. The shares implied by each item's option count under uniform answering are 30.8 / 30.8 / 22.1 / 16.3%.
  251  - **Direction option text:**
  252    - hard items: front-left plus front-right is 56.3%;
  253    - medium items: "back" is 28.9%.
  254  
  255  **What it measures.** Eight of nine families use VSI-Bench's templates verbatim (review finding 5).
  256  - R0-dev therefore measures VSI-Bench's question forms on 98 rooms that no Spatial-V2 stream and no benchmark contains (guard and census, `reports/receipt_r0dev_assets.md`).
  257  - It is a proxy for VSI-form questions, not an independent wording. A gain on it shows better answers to those forms on unseen rooms; it cannot show robustness to other wordings.
  258  - It is blind to camera motion, dynamic scenes and route planning, the tasks of dsi, vsti450 and egoexo4d_2ab. It is also blind to ScanNet and ARKit rooms.
  259  
  260  **How it is used.**
  261  - R0-dev is read once per candidate checkpoint: v1.2, and v1.2b only if Y runs.
  262  - It is read once per reference arm: B0, B1 free-form and prefill, v1.1, the Stage-2 parent, and the B1′ arms.
  263  - No threshold, data mix, step count or stopping point is tuned on it. Every Stage-3 run exports its final step only.
  264  - The thresholds in §5 are fixed in this record before any reference reading lands. Reference arms are reported against them, and the thresholds are not revised afterwards.
  265  
  266  **Blind-spot check (L10; optional; a flag, not a gate).**
  267  - *Items.* About 200 lettered camera-motion items (translation and turn, four options, option-text strata, uniform letters) on the 53 K1-heldout captures (50 rooms).
  268    - The K1 guard keeps these captures out of every Spatial-V2 training stream. Stage-2 used them only as validation [R, `logs/s2_v11_full1000/config_summary.json`:44–52].
  269    - The items come from GT poses, using the v3n `mc_camera_motion` rule and the factory's own templates. Camera items need no visual check, so no API call is needed.
  270  - *Build.* Convert them as L2 did: qid `k1ho_cam:<id>`, 32 anchor frames with timestamps from the K1 bundle tar, and an eval-only code tar with one registry entry. About 3 h of CPU work, then about 5 min per checkpoint.
  271  - *Flag.* v1.2 < v1.1 − 3 points (T4(ii)'s formula at n = 200).
  272  - *Coverage.* It covers camera motion in our own wording on unseen rooms. Dynamic content stays uncovered, because K1 captures are static.
  273  
  323  ### 5.4 T3, habit checks on R0-dev predictions (two-sided; a failure blocks the seal)
  324  **(a) Counting, 385 items.** The predicted share in each stratum must lie within ±15 pp of the gold share.
  325  
  326  | Stratum | Gold share | Allowed predicted share |
  327  |---|---:|---|
  328  | {1} | 0.0% | ≤15.0% |
  329  | {2} | 54.0% | 39.0–69.0% |
  330  | {3–4} | 29.4% | 14.4–44.4% |
  331  | {≥5} | 16.6% | 1.6–31.6% |
  332  
  333  - Gold shares: R0-dev's composition.
  334  - 15 pp exceeds the largest shift an evidence-following model with a systematic one-count overcount would produce on this composition (+8.8 pp into ≥5). It is also six or more binomial standard errors at n = 385.
  335  
  336  **(b) Letters, 1,103 items.**
  337  - Each letter's predicted share must lie within ±5 pp of the share implied by uniform answering given each item's option count (A 30.8, B 30.8, C 22.1, D 16.3%).
  338  - Letters the item does not offer must stay at or below 1% of lettered answers.
  339  - Sources:
  340    - The reference rate comes from task structure.
  341    - R0-dev's gold letters sit within 1.2 pp of it, so a correct model passes. 5 pp is about 3.5 binomial standard errors at n = 1,103.
  342    - The 1% bound is there because an out-of-range letter is a format failure that four-option training rows could plant.
  343  
  344  **(c) Room size.** Exempt, because E05 v3n has no room rows (ruling 2). It is reported as uncovered and still enters T4(ii).
  345  
  346  **(d) Object size, 293 items.**
  347  - The predicted median must lie within a factor of 2 of the gold median: 52 cm, so 26–104 cm.
  348  - The predicted share under 25 cm must lie within ±15 pp of gold: 21.8%, so 6.8–36.8%.
  349  - The predicted share at or above 2 m must lie within ±15 pp of gold: 16.0%, so 1.0–31.0%.
  350  - Sources: R0-dev's composition. A factor of 2 is one stratum of the training draw; 15 pp as in (a).
  351  
  352  **(e) Direction option text.**
  353  - Hard items: the predicted share of front-left plus front-right must lie within ±15 pp of gold: 56.3%, so 41.3–71.3%.
  354  - Medium items: the predicted share of "back" must lie within ±15 pp of gold: 28.9%, so 13.9–43.9%.
  355  - Sources as in (a). This check catches a "front" habit, whether it comes from option text or from the chiral cue.
  356  
  357  **(f) Absolute distance, 290 items.**
  358  - The predicted median must lie within a factor of 2 of the gold median: 2.18 m, so 1.09–4.36 m.
  359  - Sources as in (d). This check catches a scale habit from the unit mix of the kept distance families.
  360  
  361  ### 5.5 T4, seal (every condition must hold), and what each outcome triggers
  362  **(i) Gain.** The R0-dev macro over the nine categories (the registry's `macro_over_categories`) must satisfy v1.2 − v1.1 ≥ +1.0.
  363  - Source: the margin exceeds the 0.8-point movement that identical weights showed between environments last night.
  364  
  365  **(ii) Per-family non-regression, all nine families.** v1.2 − v1.1 ≥ −m, with m = ceil(3.7 × √(80 / n)):
  366  
  367  | Families | n | m (points) |
  368  |---|---|---:|
  369  | Direction easy, medium, hard; appearance order | 192–246 | 3 |
  370  | Relative distance, absolute distance, object size, counting | 279–385 | 2 |
  371  | Room size | 98 | 4 |
  372  
  373  - Source: the largest same-weights per-family difference on the G1 slice (B0 banked vs rebuilt: 3.7 points on 80 direction-easy items), scaled by √(80/n) to each family's size.
  374  - This condition blocks a seal that fixes counting while another skill regresses.
  375  - It is stricter than ruling 4, which named only the families the redo does not target (§10).
  376  
  377  **(iii) Geometry.** Run `fast_eval --mode native_k1` (K1-heldout: 53 captures on 50 rooms) and `--mode habitat_e0` (Hab90: 100 frames in 20 episodes) on the cold-loaded bundle, against v1.1's reading:
  378  
  379  | Metric | Allowed change from v1.1 |
  380  |---|---|
  381  | K1 rot_med | ≤ +0.5° |
  382  | K1 absrel | ≤ +0.005 |
  383  | K1 delta1 | ≥ −0.005 |
  384  | Hab90 fovfix absrel | ≤ +0.005 |
  385  | Hab90 fovfix delta1 | ≥ −0.005 |
  386  
  387  - Source: the tolerances pre-registered in `eval_g3_gate.py`:48–57 and 284–297 [V].
  388  - The reference is v1.1 because downstream would otherwise start from v1.1. The Stage-2 parent's reading is reported beside it.
  389  - Latency is reported, not gated. The G0 bundle's K1 p95 was 370 ms against the 150 ms limit, which is an architecture property, not a regression [R].
  390  - Feasibility [R, helper read of `eval_g3_gate.py`/`fast_eval.py`]:
  391    - no Python change is needed, only a new sbatch wrapper;
  392    - all inputs are on GCS (`stage2_data_v1/k1_stage2_bundle.tar`, `stage3_eval_v1/geom/habitat_rand100_smoke20_rgb_gtdepth_100frames.npz`, `da3_src.tar.zst`, `da3_deps.tar.zst`);
  393    - it takes about 15 min per checkpoint on one H100.
  394  
  395  **(iv) Slot use.** Run `eval_g3_gate.py --shuffle-on r0` on a fixed 1,000-item R0-dev subset (the items with the lowest sha256(`"slot subset v1|"` + qid)). v1.2's score drop under slot shuffling must be at least v1.1's drop − 2.0 pp.
  396  - Source: this is non-regression against the checkpoint v1.2 replaces. The drop is the difference of two readings, each subject to the 0.8-point same-weights movement; 1.6 rounded up gives 2.0.
  397  - The script's absolute `shuffle_min_drop_pp` ≥10 is reported, not gated (§10).
  398  - It takes about 45 min per checkpoint.
  399  
  400  **Flag, not a gate.** If R0-dev micro (item-pooled) v1.2 − B0 < +3.0 pp, expect no QA WIN over B0; the orchestrator decides whether downstream waits.
  401  - Both the margin and the averaging are the ones registered in `eval_g3_gate.py`:98–118 (`r0_min_delta_pp`). The macro difference is printed beside it.
  402  
  403  **Outcome → action.**
  404  | Gate outcome | Under X (v1.2 from the old parent) | Under Y (v1.2b) |
  405  |---|---|---|
  406  | T3 and T4 pass | Seal v1.2. Stop the speculative `s2_v12_lm` (stop notice). Downstream starts. Six benchmarks read once | Seal; downstream starts |
  407  | T3 fails only on statistics where the Stage-2 parent's own R0-dev reading (L3) fails in the same direction: count ≥5 above its band, size median below or <25 cm above its band, letter A above its band | **Also redo Stage-2's language stream**: `s2_v12_lm` finishes, then `s3_v12b_cov` runs, through the same gate | Stop and rethink |
  408  | T3 fails on a statistic the parent passes: count {1} or {2} band, ≥5 below its band, out-of-range letters, option text | **Stop and rethink**: the new rows planted it, and Y would plant it again | Stop and rethink |
  409  | T4(i) or (ii) fails while T3 passes | **Stop and rethink.** Downstream keeps v1.1 unless the orchestrator rules otherwise | Same |
  410  | T4(iii) or (iv) fails | Do not seal; **stop and rethink** (the Stage-3 recipe damages geometry or slot use) | Same |
  411  
  412  ### 5.6 T5, claims, and dev_twins
  413  **Claims.** The receipt's rule is unchanged: a benchmark counts as a WIN if the margin over the bar exceeds 1.0 and the paired 95% bootstrap intervals against both B0 readings exclude 0. No training choice follows from the six-benchmark numbers.
  414  
  415  **dev_twins.**
  416  - It leaves the redone model's verdict table. The six-benchmark job keeps `dev_twins` in `BENCHMARKS`, so it stays the job-178317 configuration, but the receipt's verdict table lists only vsi5130, revsi999, vsti450, dsi and egoexo4d_2ab.
  417  - It may appear only as one internal appendix line:
  418    - Under X: "dev_twins: 835 of 1,081 items were Stage-2 training rows; training-fit diagnostic, not held out."
  419    - Under Y: "dev_twins: QA-held-out (no Stage-2 or Stage-3 QA row on its 30 scenes or their siblings); its rooms were seen by geometry training; disclosed dev set."
  420  - It never selects anything and never prints as a benchmark.

======================================================================
# MATERIAL 3: receipt excerpts (reports/receipt_gate_v2_tooling.md sections 3 and 6)
   28  ## 3. Reference readings
   29  All four jobs ran once on Orchard `preempt` with one H100, none preempted, all COMPLETED 0:0, each with a passing dry run and a watchdog (`logs/gate_v2/watch_<job>_status.txt`, each ending `WATCH_EXIT COMPLETED 0:0`). Outputs: `gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/<label>/{geom,slot}/` (copies in `logs/gate_v2/refs/`).
   30  
   31  **Geometry (T4(iii) inputs).** Reference = v1.1; the parent is reported beside it.
   32  
   33  | Metric | v1.1 `9d0dbf45` (job 178395, community-3, 9 min 08 s) | Stage-2 parent `5529a5a3` (job 178400, community-4, 7 min 58 s) | parent − v1.1 | Tolerance |
   34  |---|---:|---:|---:|---|
   35  | K1-heldout rot_med (deg) | 9.0566 | 9.2705 | +0.2140 | ≤ +0.5 |
   36  | K1-heldout absrel | 0.11421 | 0.11736 | +0.00315 | ≤ +0.005 |
   37  | K1-heldout delta1 | 0.89479 | 0.88957 | **−0.00522** | ≥ −0.005 |
   38  | Hab90 fovfix absrel | 0.21760 | 0.21663 | −0.00097 | ≤ +0.005 |
   39  | Hab90 fovfix delta1 | 0.64901 | 0.65309 | +0.00408 | ≥ −0.005 |
   40  | K1 batch-1 p95 latency (ms, reported only) | 153.8 | 139.6 | | (script limit 150) |
   41  
   42  Both bundles report `heads_trained=true` (geometry, slots and LM trained). Absolute numbers are not comparable with training-time metrics (design 546: fast_eval runs the trunk in `legacy` attention without timestamps).
   43  
   44  **Slot use (T4(iv) inputs)**, 1,000-item subset, seed 0, item mean of the official score:
   45  
   46  | | v1.1 (job 178397, community-3, 39 min 33 s) | parent (job 178402, community-4, 41 min 05 s) |
   47  |---|---:|---:|
   48  | Clean | 43.71 | 42.89 |
   49  | Shuffled | 41.99 | 41.58 |
   50  | **Drop (pp)** | **1.72** (paired bootstrap 95% 0.39-3.08, SE 0.70) | **1.31** (0.10-2.50, SE 0.62) |
   51  | Answers changed by shuffling | 332 / 1,000 | 292 / 1,000 |
   52  | Absolute ≥ 10 pp (reported, not gated) | misses | misses |
   53  
   54  So the gate for v1.2 is: drop ≥ 1.72 − 2.0 = **−0.28 pp**.
   55  
   56  **Run-to-run.** Each slot job's unshuffled answers equal the same checkpoint's full R0-dev evaluation (L3 jobs 178380 and 178389) on all 1,000 items (1,000/1,000 identical texts, same item mean), so decoding is deterministic across jobs and nodes on this stack. A geometry repeat was not run (each reference job runs once); the K1/Hab90 passes have no sampling (fixed frames, `random_subsample=False`), and latency differs by 14 ms between nodes, so it is noise-prone, as the design treats it.
   57  
   58  **What the references imply for v1.2 (reported, not resolved).**
   59  - **Geometry tolerance vs Stage-3 movement.** Read as a candidate against v1.1, the parent itself fails T4(iii) on K1 delta1 (−0.00522 vs −0.005). The one Stage-3 run so far moved K1 delta1 by +0.0052 and Hab90 fovfix delta1 by −0.0041, both near the 0.005 tolerance. A v1.2 trained from the same parent that does not reproduce v1.1's K1 gain would fail T4(iii) without any damage relative to its own parent.
   60  - **Slot margin vs measurement noise.** v1.1's drop is 1.72 pp with SE 0.70 per reading, so the difference of two readings has SE about 1.0 pp against a 2.0 pp margin. Neither checkpoint comes close to the script's 10 pp; no QA sentence may say the answers use the slots (design 533-534).
   61  - **R0-dev read-out on the references (`logs/gate_v2/readout_v11_self.md`, `logs/gate_v2/verdict_s2parent_5529a5a3/20261201T132859Z/verdict.md`).** v1.1 and the parent fail the same six T3 statistics in the same direction: counting {2} below (v1.1 2.9%, parent 1.3%; band 39-69), {3-4} below (0.3%, 0.0%), ≥5 above (96.1%, 97.1%; band 1.6-31.6), letter A above (39.7%, 40.1%; band 25.8-35.8), letter C below (15.8%, 14.0%; band 17.1-27.1), hard front-left+front-right above (71.9%, 71.4%; band 41.3-71.3). They pass {1}, letters B and D, out-of-range letters (0), object size (median 27.8 / 29.3 cm; <25 cm 18.4 / 11.6%; ≥2 m 22.2 / 21.8%), medium "back" (25.3 / 22.2%) and distance median (1.94 / 1.38 m). The gate therefore fails v1.1 on counting, as it must. Macro: v1.1 44.71, parent 44.39. As a candidate against v1.1, the parent would also fail T4(ii) on absolute distance (−2.41 vs m = 2) and direction hard (−3.12 vs m = 3), so the per-family margins are about the size of one Stage-3 run's movement.
   62  - **B0 (`b0_prefill32`, identity `017d6fcd…`; full verdict `logs/gate_v2/verdict_s2parent_5529a5a3/20261201T132859Z/verdict.md`).** B0 fails T3 on a different set: counting {1} above (26.0%), {2} below (36.9%), letter B above (43.3%), hard front above (98.4%), medium "back" below (1.0%); it has one out-of-range letter (0.09%, passes). The hard front-left/front-right excess is common to all three arms. Flag inputs: R0-dev micro v1.1 43.20, parent 42.64, B0 44.08; macro v1.1 44.71, parent 44.39, B0 44.39. So v1.2 needs micro ≥ 47.08 to clear the +3.0 flag over B0 (v1.1 is −0.88 below B0 on micro).
   63  - **End-to-end procedure test.** `gate_verdict.sh` with the parent as the candidate (all references present) reads: T3 FAIL on the six parent-held statistics, T4(i) FAIL (−0.32), T4(ii) FAIL (distance, hard), T4(iii) FAIL (K1 delta1), T4(iv) PASS (1.31 ≥ −0.28), flag raised (−1.43 micro vs B0), OUTCOME row 5.
   64  
   89  ## 6. Ambiguities in sections 5.4-5.5 (readings applied, flagged, not silently resolved)
   90  Each item quotes the design, states the reading the tooling applies, and why it matters. The orchestrator should confirm or overrule each before v1.2 is read; changing a reading changes no threshold.
   91  
   92  1. **Which "qid" the slot subset hashes.** Design 395: "the items with the lowest sha256(`"slot subset v1|"` + qid)". The manifest qid is `r0_dev:r0_<hex>`; the source question file's is `r0_<hex>`. The two readings pick different subsets (458 of 1,000 items shared). Applied: the manifest qid, the key on every prediction row. Proposed: confirm.
   93  2. **Share denominators.** Design 324 "The predicted share in each stratum", 337 "Each letter's predicted share", 353-354 option-text shares. Applied: the family's items (385, 1,103, 192, 194, 293), so an unparsed answer lowers every share. The parsed-only share is printed beside each. Today unparsed = 0 for v1.1, so the readings agree.
   94  3. **"lettered answers".** Design 338: "Letters the item does not offer must stay at or below 1% of lettered answers." Applied: the 1,103 lettered items. The other reading, answers that parse to a letter, can flip a result at the boundary (11/1,103 passes, 11/1,099 fails). The rate under both readings is printed.
   95  4. **Out-of-range letters cannot be computed with the scorer as is.** The scorer's `parse_mcq_letter` returns None for a letter beyond the item's options, so `parsed` never shows one. Applied: when the scorer returns None, an answer whose whole segment is one letter beyond the item's options ("E", "(E).", "Answer: E") counts as out of range; everything else is unparsed. Letter shares in (b) count in-range letters only.
   96  5. **Letter-share centers.** Design 337 prints "A 30.8, B 30.8, C 22.1, D 16.3%" and also defines them as "the share implied by uniform answering given each item's option count", whose exact values are 30.82/30.82/22.11/16.25. At an attainable edge they disagree (395 A answers of 1,103 = 35.81%: inside the exact band, outside the printed one). Applied: the printed numbers; a BOUNDARY NOTE is printed when the exact rates would decide differently.
   97  6. **Counting strata for non-integers and 0.** Design 328-331 name {1}, {2}, {3-4}, ≥5. Applied: x = 1, x = 2, 3 ≤ x ≤ 4, x ≥ 5; so 3.5 counts in {3-4}, while 0 and non-integers in (1,2), (2,3), (4,5) fall in no stratum (printed as "outside"). A model that answers 0 often is not caught by the {1} band.
   98  7. **Medians with no parsed answer** are undefined and FAIL without a direction (so they never count as a habit shared with the parent).
   99  8. **Row 2 vs row 3 of the outcome table.** Row 2 (design 407): "T3 fails only on statistics where the Stage-2 parent's own R0-dev reading (L3) fails in the same direction: count ≥5 above its band, size median below or <25 cm above its band, letter A above its band". Row 3 (408): "T3 fails on a statistic the parent passes: count {1} or {2} band, ≥5 below its band, out-of-range letters, option text". Applied: the criterion (every failed statistic failed by the parent in the same direction → row 2; otherwise row 3); the listed statistics are read as examples. This matters now: an over-counting habit necessarily pushes {2} and {3-4} below their bands (v1.1: ≥5 at 96.1%, {2} at 2.9%, {3-4} at 0.3%), and row 3 names "{2} band". Under the binding reading, a v1.2 that keeps the parent's over-count would go to row 3 (stop) even when the parent fails {2} the same way; under the applied reading it goes to row 2 (redo Stage-2 LM). The read-out prints the failed statistics that row 2 does not name. Failed statistics the table names nowhere (letter C, {3-4}, size ≥2 m, distance median) follow the criterion. A parent failure in the opposite direction counts as "parent does not share it" (row 3).
  100  9. **Precedence.** Rows 2-5 can hold at once. Applied: row 5 (T4(iii)/(iv) fail) first; then a T3 failure (row 2/3) even if T4(i)/(ii) also fail (row 4 says "while T3 passes"); then row 4; row 1 only when every check passes. While geometry or slot is pending, a row 2/3/4 outcome is printed PROVISIONAL.
  101  10. **Registry rounding.** Design 362 names "the registry's `macro_over_categories`", which rounds each category to 4 decimals before averaging. Applied: the registry numbers for T4(i) and (ii); the unrounded difference is printed with a BOUNDARY NOTE if it would decide differently. The B0 flag uses unrounded item means, as `eval_g3_gate.gate_r0_dev` does.
  102  11. **Geometry boundary arithmetic.** `eval_g3_gate.py`:296 compares raw floats, so a change of exactly 0.005 can fail by float error (0.0050000000000000044). Applied: the design's decimal inequality, with a 1e-12 slack that absorbs float error only. Also added (not thresholds): a reading is INVALID unless it has 53 K1 clips, 100 Hab90 frames in 20 episodes and finite values.
  103  12. **"score drop".** Design 395: "v1.2's score drop under slot shuffling". Applied: the script's `drop_pp`, the item mean (micro) over the 1,000 items of clean minus shuffled score (numeric items score by MRA, fractional), not a macro.
  104  13. **T4(iv) uses `eval_g3_gate.py`, which requires `--dev-twins-jsonl`.** Design 395 says to run the script with `--shuffle-on r0`; it also evaluates every dev_twins item unshuffled. Applied: an empty dev_twins file, so only R0-dev items are read; the script's other sub-gates then FAIL by construction and it exits 1 (expected and checked).
  105  14. **Which B0 reading the flag uses.** Design 400: "micro v1.2 − B0". Applied: the `b0_prefill32` R0-dev arm (the only B0 R0-dev reading), identity `017d6fcd…`.
  106  

======================================================================
# MATERIAL 4: unified diff of every v2.1 file against its v2 counterpart (logs/gate_v2/v2_1_tests/tooling_v2_to_v2_1.diff)
################ diff -u gate_readout_v2.py gate_readout_v2_1.py
--- gate_readout_v2.py	2026-12-01 07:29:15.292860801 -0500
+++ gate_readout_v2_1.py	2026-12-01 11:10:33.334344427 -0500
@@ -1,26 +1,48 @@
-"""Gate read-out v2 for R0-dev predictions: T3 (habit checks) and the R0-dev parts of T4, mapped to the design's actions.
+"""Gate read-out v2.1 for R0-dev predictions: T3 and the R0-dev parts of T4, as amended, mapped to the v2.1 outcomes.
 
-Specification: reports/design_s3_redo_v2.md (the "design"), sections 4, 5.4 (T3) and 5.5 (T4). Every threshold below is a
-named constant that cites the design line it comes from; nothing was added and no number was changed. It reads stored
-predictions and re-scores them with the evaluation code's own scorer (eval_7bench_qa.py, loaded by path); it produces and
-grades no answer. Gold is read from the R0-dev manifest only to re-score and to confirm the composition constants.
+Specification: reports/design_s3_redo_v2.md (the "design") sections 4, 5.4 (T3) and 5.5 (T4), as amended by
+reports/design_s3_redo_v2_1_gate_addendum.md (the "addendum"). Constants that the addendum changed or added cite its rule
+tag (A2.x, A3.x, A4.x); every other constant is the v2 value with its design line. Like v2, it reads stored predictions
+and re-scores them with the evaluation code's own scorer (eval_7bench_qa.py, loaded by path); it produces and grades no
+answer. Gold is read from the R0-dev manifest only to re-score and to confirm the composition constants.
+
+Changes from gate_readout_v2.py (and nothing else):
+  A4.6 T3(a) gains one statistic: the share of the 385 counting items whose answer falls in no stratum (parsed but outside
+       {1}, {2}, {3-4}, >=5, i.e. 0, negatives and non-integers below 5 outside [3, 4], or unparsed) must be <= 15.0%: the
+       design's own +-15 pp rule applied to a pseudo-stratum whose gold share is 0.0%.
+  A2   T4(ii) per-family non-regression has two floors per family, each with a noise allowance:
+         v1.1 floor (all nine families):            cand_f - v11_f >= -a_f(v1.1)
+         B0 floor (the eight covered families):     cand_f - b0_f  >= -a_f(B0)     (room size: uncovered, reported only)
+       with a_f(ref) = min(max(m_f, 2 x SE_f(ref)), 9); m_f = ceil(3.7 x sqrt(80 / n_f)) as in the design (365-371); SE_f(ref) the
+       bootstrap SE of the mean paired per-item score difference (x100) over the family's items. Differences use the
+       registry numbers (reading 10). T4(i) (+1.0 macro over v1.1) is unchanged; its paired SE is printed, not gated.
+  A3   Outcomes (both stages redone): 1 seal; 2 do not seal, geometry or slot (T4(iii)/(iv) FAIL); 3 do not seal, habit or
+       score (T3, T4(i) or T4(ii) FAIL with T4(iii) and T4(iv) not failing); PENDING otherwise. The old row-2/row-3 split is
+       printed as a diagnostic only.
+  A1   T4(iii) counts only a v2.1 geometry verdict (geom_compare_v2_1.py, kind gate_v2_1_geom_verdict).
+  B0 predictions are required (they now gate T4(ii)); --reference-test allows a reference arm as the candidate; --no-qa
+  decides on T4(iii)/(iv) alone when the candidate's predictions are unavailable (A3.2).
 
 Usage (python >= 3.8 with numpy; e.g. /scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -B -I):
-  gate_readout_v2.py --candidate <merged_preds.jsonl> --candidate-sha <bundle weights sha256> --v11 <merged_preds.jsonl>
-                     [--parent <merged_preds.jsonl>] [--b0 <merged_preds.jsonl>]
-                     [--geom-verdict <geom_verdict.json>] [--slot-verdict <slot_verdict.json>]
-                     [--manifest r0_dev.jsonl] [--scorer eval_7bench_qa.py] [--candidate-label v12]
+  gate_readout_v2_1.py --candidate <merged_preds.jsonl> --candidate-sha <bundle weights sha256> --v11 <merged_preds.jsonl>
+                       --b0 <merged_preds.jsonl> [--parent <merged_preds.jsonl>]
+                       [--geom-verdict <geom_verdict_v2_1.json>] [--slot-verdict <slot_verdict.json>]
+                       [--manifest r0_dev.jsonl] [--scorer eval_7bench_qa.py] [--candidate-label v12b]
+                       [--reference-test --candidate-source bundle|hf_baseline]
+  gate_readout_v2_1.py --no-qa "<why the candidate's predictions are unavailable>" --candidate-sha <sha>
+                       [--geom-verdict ...] [--slot-verdict ...]      (addendum A3.2: outcome 2 on a T4(iii)/(iv) FAIL, else PENDING)
 Prediction files: eval_7bench_qa.py merged_preds.jsonl (header + rows with qid, benchmark, category, pred_text, score).
 Every arm's header identity must equal its expected sha (candidate: --candidate-sha; references: constants below), and its
 header model_source must be "bundle" (B0: "hf_baseline"); mock predictions are refused.
-Geometry and slot verdicts (geom_compare.py / slot_compare.py output) count only if they name this candidate's and v1.1's
-bundle shas; otherwise they are INVALID and the outcome stays PENDING.
+Geometry and slot verdicts (geom_compare_v2_1.py / slot_compare.py output) count only if they have the expected kind and name
+this candidate's and v1.1's bundle shas; otherwise they are INVALID and the outcome cannot be 1.
 
-Readings of open design text that this script applies (flagged in reports/receipt_gate_v2_tooling.md section 6):
+Readings of open design text that this script applies (receipt section 6; ruled on in addendum A4):
   R1 Shares use the family's items as denominator (385 counting, 1,103 lettered, 192 hard, 194 medium, 293 object size):
      an unparsed prediction counts in no stratum / letter / option text. The parsed-only share is printed beside it.
   R2 Counting strata on the parsed number: {1}: x == 1; {2}: x == 2; {3-4}: 3 <= x <= 4 (so 3.5 counts); {>=5}: x >= 5.
-     Other values (0, negatives, non-integers in (1,2), (2,3), (4,5)) fall in no stratum and are printed as "outside".
+     Other values (0, negatives, non-integers in (1,2), (2,3), (4,5)) fall in no stratum and are printed as "outside";
+     A4.6 bounds their share together with unparsed answers.
   R3 Letters: the scorer's own parse (parse_mcq_letter with the item's options) decides every in-range letter. Only when
      it returns None is the answer checked for an explicit out-of-range letter: the whole answer segment is one letter,
      optionally after "answer:" / "the answer is" ("E", "(E).", "Answer: E"), and E is beyond the item's options. Letter shares
@@ -28,14 +50,11 @@
      1,103 lettered items ("lettered answers"); the parsed-only rate is printed beside it.
   R4 Medians use parsed predictions only; a median with no parsed prediction is "undefined" and FAILS (no direction).
      Numbers are read in the unit the question asks for (cm for object size, m for distance), as the scorer reads them.
-  R5 Outcome row 2 vs row 3: row 2 needs every failed T3 statistic to be failed by the Stage-2 parent in the same
-     direction; the statistics the design lists in rows 2 and 3 are read as examples of that criterion.
-  R6 Precedence: T4(iii)/(iv) failure -> row 5; else a T3 failure -> row 2 or 3 (even if T4(i)/(ii) also fail; printed
-     as PROVISIONAL while T4(iii)/(iv) are pending, since row 5 would take precedence); else a T4(i)/(ii) failure -> row 4;
-     else all pass -> row 1.
+  R5, R6 (row 2 vs row 3; precedence of rows 2-5) are replaced by the A3 outcomes.
   R7 T4(i)/(ii) decide on the registry's numbers (eval_7bench_qa.aggregate, per-category scores rounded to 4 decimals, as
      design 362 names "the registry's macro_over_categories"), recomputed from re-scored rows and the manifest's
      categories; the unrounded difference is printed and a BOUNDARY NOTE is printed if it would decide differently.
+     A2's standard errors use the unrounded per-item scores.
   R8 Bands are inclusive; values are compared after rounding to 9 decimals (float representation only).
   R9 Letter-share centers are the design's printed numbers (30.8/30.8/22.1/16.3); the exact option-count rates
      (30.82/30.82/22.11/16.25) are printed, and a BOUNDARY NOTE is printed if they would decide differently.
@@ -53,6 +72,8 @@
 from collections import Counter
 from pathlib import Path
 
+import numpy as np
+
 WS = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
 DEFAULT_MANIFEST = WS / "stage/r0dev_eval/out/r0_dev.jsonl"
 DEFAULT_SCORER = WS / "stage/r0dev_eval/code/spatial_v2/eval_7bench_qa.py"
@@ -79,6 +100,7 @@
     "count_ge5": (1.6, 31.6),     # design 331: {>=5} gold 16.6%, allowed 1.6-31.6%
 }
 COUNT_GOLD = {"count_eq1": 0.0, "count_eq2": 54.0, "count_3to4": 29.4, "count_ge5": 16.6}  # design 246
+COUNT_NONE_BAND = (0.0, 15.0)   # addendum A4.6: no-stratum share, gold 0.0% (design 246 shares sum to 100%) +-15 pp (design 324)
 # (b) Letters, 1,103 items: within +-5 pp of the uniform-answering share for each item's option count (design 337)
 LETTER_UNIFORM = {"A": 30.8, "B": 30.8, "C": 22.1, "D": 16.3}   # design 337 (and 250)
 LETTER_TOL_PP = 5.0                                             # design 337: "within +-5 pp"
@@ -99,34 +121,37 @@
 ABSDIST_GOLD_MEDIAN = 2.18            # design 248
 ROOM_GOLD_MEDIAN = 19.2               # design 249 (composition check only; (c) is exempt)
 
-# ---- T4 R0-dev parts (design section 5.5) ----
-GAIN_MIN_PP = 1.0                      # design 362: macro v1.2 - v1.1 >= +1.0
-NONREG_BASE = 3.7                      # design 365: m = ceil(3.7 x sqrt(80 / n))
+# ---- T4 R0-dev parts (design section 5.5, amended) ----
+GAIN_MIN_PP = 1.0                      # design 362: macro v1.2 - v1.1 >= +1.0 (unchanged, addendum A2.4)
+NONREG_BASE = 3.7                      # design 365: m = ceil(3.7 x sqrt(80 / n)) (unchanged)
 NONREG_REF_N = 80                      # design 365
 NONREG_TABLE_M = {                     # design 367-371 (checked against the formula)
     "object_rel_direction_easy": 3, "object_rel_direction_medium": 3, "object_rel_direction_hard": 3,
     "obj_appearance_order": 3, "object_rel_distance": 2, "object_abs_distance": 2, "object_size_estimation": 2,
     "object_counting": 2, "room_size_estimation": 4,
 }
+UNCOVERED_FAMILIES = {"room_size_estimation"}   # addendum A2.3: no E05 v3n rows (design 200, 344); B0 floor reported only
+QA_SE_MULT = 2.0                       # addendum A2.2: allowance a = min(max(m, 2 x SE), QA_CAP_PP)
+QA_CAP_PP = 9.0                        # addendum A2.2: no family may lose more than 9 points (1.0 macro point over nine
+                                       # families: the whole gain T4(i) requires, design 362), whatever its SE
+QA_BOOT_B = 10000                      # addendum A2.2: bootstrap resamples (items within the family, paired)
+QA_BOOT_SEED = 20261201                # addendum A2.2: numpy default_rng seed, one fresh generator per (family, reference)
 MICRO_FLAG_PP = 3.0                    # design 400: flag if R0-dev micro v1.2 - B0 < +3.0 pp (eval_g3_gate.py r0_min_delta_pp)
+GEOM_VERDICT_KIND = "gate_v2_1_geom_verdict"   # addendum A1.5
+SLOT_VERDICT_KIND = "gate_v2_slot_verdict"     # T4(iv) unchanged (addendum A5)
 
 CAT = {"count": "object_counting", "size": "object_size_estimation", "abs": "object_abs_distance",
        "room": "room_size_estimation", "hard": "object_rel_direction_hard", "medium": "object_rel_direction_medium"}
-ROW2_LISTED = {("count_ge5", "above"), ("size_median", "below"), ("size_lt25", "above"), ("letter_A", "above")}  # design 407
 
-ACTIONS = {  # design 403-410
-    1: ("T3 and T4 pass",
-        "X: Seal v1.2. Stop the speculative s2_v12_lm (stop notice). Downstream starts. Six benchmarks read once",
-        "Y: Seal; downstream starts"),
-    2: ("T3 fails only on statistics the Stage-2 parent's own R0-dev reading fails in the same direction",
-        "X: Also redo Stage-2's language stream: s2_v12_lm finishes, then s3_v12b_cov runs, through the same gate",
-        "Y: Stop and rethink"),
-    3: ("T3 fails on a statistic the parent passes",
-        "X: Stop and rethink: the new rows planted it, and Y would plant it again", "Y: Stop and rethink"),
-    4: ("T4(i) or (ii) fails while T3 passes",
-        "X: Stop and rethink. Downstream keeps v1.1 unless the orchestrator rules otherwise", "Y: Same"),
-    5: ("T4(iii) or (iv) fails",
-        "X: Do not seal; stop and rethink (the Stage-3 recipe damages geometry or slot use)", "Y: Same"),
+OUTCOMES = {  # addendum A3.1
+    1: ("SEAL", "every check passes (T3, T4(i), T4(ii), T4(iii), T4(iv)), each bound to this candidate's bundle",
+        "Seal the candidate. Downstream fine-tunes start from it. The six benchmarks are read once."),
+    2: ("DO NOT SEAL: geometry or slot", "T4(iii) or T4(iv) fails, whatever else fails",
+        "Do not seal. v1.1 stays the reference checkpoint downstream starts from unless the orchestrator rules otherwise. "
+        "Diagnose the geometry or slot regression. No automatic retraining."),
+    3: ("DO NOT SEAL: habit or score", "T3, T4(i) or T4(ii) fails while neither T4(iii) nor T4(iv) fails",
+        "Do not seal. Diagnose. No further automatic retraining (both stages are already redone). v1.1 stays the reference "
+        "checkpoint unless the orchestrator rules otherwise."),
 }
 # R3: the whole answer segment is one letter, optionally after "answer:" / "the answer is" ("E", "(E).", "Answer: E")
 _WHOLE_LETTER_RE = re.compile(r"^(?:(?:the\s+)?answer\s*(?:is)?\s*[:\-]?\s*)?\**\(?([A-Za-z])\)?\**[\.\):]?$", re.IGNORECASE)
@@ -208,7 +233,7 @@
         if badcat:
             raise SystemExit(f"{key}: {len(badcat)} rows carry a category different from the manifest (e.g. {badcat[:3]})")
         self.rescore_mismatch = 0
-        self.parsed, self.letter, self.oor = {}, {}, {}
+        self.parsed, self.letter, self.oor, self.score = {}, {}, {}, {}
         scored = []
         for q, r in self.rows.items():
             m = man[q]
@@ -216,6 +241,7 @@
             if abs(s - float(r["score"])) > 1e-9:
                 self.rescore_mismatch += 1
             self.parsed[q] = p
+            self.score[q] = float(s)
             if m.get("options"):
                 self.letter[q] = p  # the scorer's in-range letter or None
                 self.oor[q] = out_of_range_letter(E, str(r["pred_text"]), len(m["options"])) if p is None else None
@@ -252,10 +278,15 @@
     k = {"count_eq1": sum(1 for v in num if v == 1), "count_eq2": sum(1 for v in num if v == 2),
          "count_3to4": sum(1 for v in num if 3 <= v <= 4), "count_ge5": sum(1 for v in num if v >= 5)}
     outside = len(num) - sum(k.values())
+    unparsed = len(qs) - len(num)
     for sid, lab in (("count_eq1", "{1}"), ("count_eq2", "{2}"), ("count_3to4", "{3-4}"), ("count_ge5", ">=5")):
         out.append(check(sid, "T3(a)", f"counting share {lab}", pct(k[sid], len(qs)), COUNT_BANDS[sid],
                          f"{k[sid]}/{len(qs)} items (gold {COUNT_GOLD[sid]}%); parsed-only {pct(k[sid], len(num)):.1f}% of {len(num)}; "
-                         f"parsed outside every stratum {outside}; unparsed {len(qs) - len(num)}", "design 324-331"))
+                         f"parsed outside every stratum {outside}; unparsed {unparsed}", "design 324-331"))
+    vals_out = sorted({v for v in num if not (v == 1 or v == 2 or 3 <= v <= 4 or v >= 5)}, key=lambda x: (x != x, x))[:8]
+    out.append(check("count_none", "T3(a)", "counting share in no stratum", pct(outside + unparsed, len(qs)), COUNT_NONE_BAND,
+                     f"{outside + unparsed}/{len(qs)} items (gold 0.0%): parsed outside every stratum {outside} (values e.g. {vals_out}), "
+                     f"unparsed {unparsed}", "addendum A4.6"))
     # (b) letters (R3)
     lq = [q for q in man if man[q].get("options")]
     inr = [arm.letter[q] for q in lq if arm.letter[q] is not None]
@@ -338,6 +369,7 @@
     got = {
         "count_eq1": pct(sum(c == 1 for c in cnt), len(cnt)), "count_eq2": pct(sum(c == 2 for c in cnt), len(cnt)),
         "count_3to4": pct(sum(3 <= c <= 4 for c in cnt), len(cnt)), "count_ge5": pct(sum(c >= 5 for c in cnt), len(cnt)),
+        "count_none": pct(sum(not (c == 1 or c == 2 or 3 <= c <= 4 or c >= 5) for c in cnt), len(cnt)),
         "size_median": statistics.median(size), "size_lt25": pct(sum(x < 25 for x in size), len(size)),
         "size_ge200": pct(sum(x >= 200 for x in size), len(size)), "absdist_median": statistics.median(absd),
         "room_median": statistics.median(room),
@@ -345,8 +377,8 @@
         "hard_front": pct(sum(ot(m) in ("front-left", "front-right") for m in hard), len(hard)),
         "medium_back": pct(sum(ot(m) == "back" for m in med), len(med)),
     }
-    want = {**COUNT_GOLD, "size_median": SIZE_GOLD["median_cm"], "size_lt25": SIZE_GOLD["lt25"], "size_ge200": SIZE_GOLD["ge200"],
-            "absdist_median": ABSDIST_GOLD_MEDIAN, "room_median": ROOM_GOLD_MEDIAN,
+    want = {**COUNT_GOLD, "count_none": 0.0, "size_median": SIZE_GOLD["median_cm"], "size_lt25": SIZE_GOLD["lt25"],
+            "size_ge200": SIZE_GOLD["ge200"], "absdist_median": ABSDIST_GOLD_MEDIAN, "room_median": ROOM_GOLD_MEDIAN,
             **{f"uniform_{X}": LETTER_UNIFORM[X] for X in "ABCD"}, **{f"gold_{X}": LETTER_GOLD[X] for X in "ABCD"}, **DIR_GOLD}
     bad = {k: (round(got[k], 3), want[k]) for k in want if abs(got[k] - want[k]) > 0.051}
     return got, bad, len(lq)
@@ -360,14 +392,31 @@
     return "undefined" if (isinstance(v, float) and math.isnan(v)) else f"{v:.2f}"
 
 
+def qa_allowance(m, se):
+    """Addendum A2.2: a = min(max(m, 2 x SE), 9)."""
+    return min(max(m, QA_SE_MULT * se), QA_CAP_PP)
+
+
+def boot_se(d):
+    rng = np.random.default_rng(QA_BOOT_SEED)
+    idx = rng.integers(0, len(d), size=(QA_BOOT_B, len(d)))
+    return float(d[idx].mean(axis=1).std(ddof=1))
+
+
 def load_verdict(path, kind, cand_sha, v11_sha):
-    """A T4(iii)/(iv) verdict counts only if it names this candidate's and v1.1's bundle shas and has no problems."""
+    """A T4(iii)/(iv) verdict counts only if it has the expected kind, names this candidate's and v1.1's bundle shas and
+    has no recorded problems."""
     if not path:
         return "PENDING", "no verdict file given"
     p = Path(path)
     if not p.is_file():
         return "PENDING", f"{path} missing"
-    d = json.loads(p.read_text())
+    try:
+        d = json.loads(p.read_text())
+    except Exception as e:  # a malformed verdict is INVALID, never a crash (addendum A3.2)
+        return "INVALID", f"unreadable verdict {path}: {type(e).__name__}"
+    if not isinstance(d, dict):
+        return "INVALID", f"verdict {path} is not a JSON object"
     if d.get("kind") != kind:
         return "INVALID", f"kind {d.get('kind')} != {kind}"
     if d.get("candidate_bundle_sha256") != cand_sha or d.get("v11_bundle_sha256") != v11_sha:
@@ -377,45 +426,91 @@
         return "INVALID", f"verdict {d.get('verdict')}: {d.get('reasons') or d.get('problems')}"
     if d["verdict"] == "PASS" and (d.get("reasons") or d.get("problems")):
         return "INVALID", f"PASS with recorded problems: {d.get('reasons') or d.get('problems')}"
+    if d.get("fallback_used"):
+        return d["verdict"], f"{path}; NOTE: Hab90 judged by tolerance alone (addendum A1.4 fallback)"
     return d["verdict"], path
 
 
+def decide_outcome(hs_fail, v3, v4):
+    """Addendum A3.1-A3.2. hs_fail: failed habit/score checks (T3, T4(i), T4(ii)); v3, v4: T4(iii)/(iv) verdicts
+    (PASS, FAIL, PENDING or INVALID). Returns (outcome 1/2/3 or None for PENDING, reason)."""
+    gs_fail = [f"T4({x})" for x, v in (("iii", v3), ("iv", v4)) if v == "FAIL"]
+    pend = [f"T4({x})={v}" for x, v in (("iii", v3), ("iv", v4)) if v not in ("PASS", "FAIL")]
+    if gs_fail:
+        return 2, f"failed: {gs_fail + list(hs_fail)}"
+    if hs_fail:
+        return 3, f"failed: {list(hs_fail)}" + (f"; still pending or invalid: {pend} (a FAIL there would make it outcome 2; "
+                                                f"the decision not to seal is already final)" if pend else "")
+    if not pend:
+        return 1, "every condition holds, with geometry and slot verdicts bound to this candidate's bundle"
+    return None, f"T3, T4(i) and T4(ii) pass; {pend}"
+
+
+def no_qa(a):
+    """Addendum A3.2: with the QA checks unavailable, a geometry or slot FAIL still decides outcome 2; otherwise PENDING."""
+    print(f"# Gate read-out v2.1, QA checks unavailable ({a.no_qa}): candidate = {a.candidate_label}\n")
+    v11 = REF_SHA["v11"]
+    v3 = load_verdict(a.geom_verdict, GEOM_VERDICT_KIND, a.candidate_sha, v11)
+    v4 = load_verdict(a.slot_verdict, SLOT_VERDICT_KIND, a.candidate_sha, v11)
+    print(f"- T3, T4(i), T4(ii): UNAVAILABLE ({a.no_qa})")
+    print(f"- T4(iii) geometry [addendum A1]: {v3[0]} ({v3[1]})")
+    print(f"- T4(iv) slot use [design 395-398, unchanged]: {v4[0]} ({v4[1]})")
+    print("\n## Outcome -> action [addendum A3.1-A3.2]\n")
+    if "FAIL" in (v3[0], v4[0]):
+        name, cond, act = OUTCOMES[2]
+        print(f"OUTCOME: 2 {name}: {cond} (T4(iii)={v3[0]} T4(iv)={v4[0]}; QA checks unavailable)\n- Action: {act}")
+    else:
+        print(f"OUTCOME: PENDING (QA checks unavailable: {a.no_qa}; T4(iii)={v3[0]} T4(iv)={v4[0]}). Fetch or repair the "
+              f"candidate's R0-dev predictions and run the verdict again; a completed R0-dev evaluation is never repeated (design 261).")
+
+
 def main():
     ap = argparse.ArgumentParser()
-    ap.add_argument("--candidate", required=True)
+    ap.add_argument("--candidate", default=None)
     ap.add_argument("--candidate-sha", required=True, help="candidate bundle weights sha256 (must equal the predictions' header)")
     ap.add_argument("--candidate-label", default="candidate")
-    ap.add_argument("--v11", required=True)
-    ap.add_argument("--parent", default=None)
+    ap.add_argument("--v11", default=None)
     ap.add_argument("--b0", default=None)
+    ap.add_argument("--parent", default=None)
     ap.add_argument("--geom-verdict", default=None)
     ap.add_argument("--slot-verdict", default=None)
     ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
     ap.add_argument("--scorer", default=str(DEFAULT_SCORER))
+    ap.add_argument("--reference-test", action="store_true", help="a reference arm read as the candidate (never a gate verdict)")
+    ap.add_argument("--candidate-source", default="bundle", choices=("bundle", "hf_baseline"))
+    ap.add_argument("--no-qa", default=None, metavar="REASON",
+                    help="the candidate's R0-dev predictions are unavailable or unreadable: decide on T4(iii)/(iv) only (addendum A3.2)")
     a = ap.parse_args()
+    if a.no_qa is not None:
+        return no_qa(a)
+    if not (a.candidate and a.v11 and a.b0):
+        raise SystemExit("--candidate, --v11 and --b0 are required unless --no-qa is given")
+    if a.candidate_source != "bundle" and not a.reference_test:
+        raise SystemExit("--candidate-source other than bundle is allowed only with --reference-test")
     E = load_scorer(Path(a.scorer))
     mp = Path(a.manifest)
     msha = sha256(mp)
     man = load_manifest(mp)
-    print(f"# Gate read-out v2 (design_s3_redo_v2.md 5.4-5.5): candidate = {a.candidate_label}\n")
+    tag = "REFERENCE TEST (not a gate verdict): " if a.reference_test else ""
+    print(f"# Gate read-out v2.1 (design 5.4-5.5 as amended by the v2.1 addendum): {tag}candidate = {a.candidate_label}\n")
     print(f"- scorer: {a.scorer} sha256 {sha256(Path(a.scorer))[:16]}...")
     print(f"- manifest: {mp} sha256 {msha[:16]}... {'OK' if msha == MANIFEST_SHA256 else 'MISMATCH (expected ' + MANIFEST_SHA256[:16] + ')'}; "
           f"items {len(man)} (expected {N_ITEMS})")
     got, bad, nlet = composition_check(man, E)
-    print(f"- composition constants vs manifest: {'all match the design (to 0.05)' if not bad else 'MISMATCH ' + json.dumps(bad)}; lettered {nlet}")
+    print(f"- composition constants vs manifest: {'all match the design (to 0.05)' if not bad else 'MISMATCH ' + json.dumps(bad)}; "
+          f"lettered {nlet}; counting gold outside every stratum {got['count_none']:.1f}%")
     if msha != MANIFEST_SHA256 or len(man) != N_ITEMS or nlet != N_LETTERED or bad:
         raise SystemExit("manifest does not match the design's R0-dev; refusing to read")
 
-    arms = {"candidate": Arm("candidate", a.candidate_label, a.candidate, man, E, a.candidate_sha),
-            "v11": Arm("v11", "v1.1", a.v11, man, E, REF_SHA["v11"])}
+    arms = {"candidate": Arm("candidate", a.candidate_label, a.candidate, man, E, a.candidate_sha, want_source=(a.candidate_source,)),
+            "v11": Arm("v11", "v1.1", a.v11, man, E, REF_SHA["v11"]),
+            "b0": Arm("b0", "B0", a.b0, man, E, REF_SHA["b0"], want_source=("hf_baseline",))}
     if a.parent:
-        arms["parent"] = Arm("parent", "Stage-2 parent", a.parent, man, E, REF_SHA["parent"])
-    if a.b0:
-        arms["b0"] = Arm("b0", "B0", a.b0, man, E, REF_SHA["b0"], want_source=("hf_baseline",))
+        arms["parent"] = Arm("parent", "Stage-2 parent (old, 5529a5a3)", a.parent, man, E, REF_SHA["parent"])
     print("\n## Inputs\n")
     for k, arm in arms.items():
         unp = sum(1 for q in man if arm.parsed[q] is None)
-        print(f"- {k} ({arm.name}): {arm.path} | identity {str(arm.identity)[:16]}... OK | n={len(arm.rows)} | "
+        print(f"- {k} ({arm.name}): {arm.path} | identity {str(arm.identity)[:16]}... OK | source {arm.source} | n={len(arm.rows)} | "
               f"re-score mismatches vs stored score: {arm.rescore_mismatch} | unparsed {unp} | "
               f"macro {arm.agg['official_pct']:.4f} micro {arm.agg['micro_pct']:.4f}")
         if arm.rescore_mismatch:
@@ -446,87 +541,98 @@
         print(f"T3 ({k}, reference reading): {'PASS' if not f else 'FAIL on ' + ', '.join(f)}")
 
     # ---- T4 (i), (ii), flag ----
-    C, V = arms["candidate"], arms["v11"]
+    C, V, B = arms["candidate"], arms["v11"], arms["b0"]
+    by_cat = {}
+    for q, m in man.items():
+        by_cat.setdefault(m["category"], []).append(q)
     print("\n## T4 (R0-dev parts)\n")
     gain = C.agg["official_pct"] - V.agg["official_pct"]
     raw_gain = C.raw_macro - V.raw_macro
     t4i = round(gain, 9) >= GAIN_MIN_PP
-    print(f"- T4(i) gain [design 362]: registry macro {C.agg['official_pct']:.4f} - v1.1 {V.agg['official_pct']:.4f} = {gain:+.4f} "
-          f"(need >= +{GAIN_MIN_PP}) -> {'PASS' if t4i else 'FAIL'}; unrounded {raw_gain:+.6f}"
-          + ("" if (round(raw_gain, 9) >= GAIN_MIN_PP) == t4i else " BOUNDARY NOTE: the unrounded gain decides differently"))
-    print(f"- T4(ii) per-family non-regression [design 365-371], m = ceil({NONREG_BASE} x sqrt({NONREG_REF_N}/n)):\n")
-    print("| family | n | m | candidate | v1.1 | diff | verdict |")
-    print("|---|---:|---:|---:|---:|---:|---|")
+    se_fam_v = {}
+    for cat in sorted(FAMILY_N):
+        d = np.array([100.0 * (C.score[q] - V.score[q]) for q in by_cat[cat]])
+        se_fam_v[cat] = boot_se(d)
+    se_macro = math.sqrt(sum(s * s for s in se_fam_v.values())) / len(se_fam_v)
+    print(f"- T4(i) gain [design 362; unchanged, addendum A2.4]: registry macro {C.agg['official_pct']:.4f} - v1.1 "
+          f"{V.agg['official_pct']:.4f} = {gain:+.4f} (need >= +{GAIN_MIN_PP}) -> {'PASS' if t4i else 'FAIL'}; unrounded {raw_gain:+.6f}"
+          + ("" if (round(raw_gain, 9) >= GAIN_MIN_PP) == t4i else " BOUNDARY NOTE: the unrounded gain decides differently")
+          + f"; paired SE of the macro difference {se_macro:.2f} (reported, not gated)")
+    print(f"- T4(ii) per-family non-regression [design 365-371 as amended, addendum A2.1-A2.3]: two floors per family; "
+          f"allowance a = min(max(m, {QA_SE_MULT:g} x SE), {QA_CAP_PP:g}), m = ceil({NONREG_BASE} x sqrt({NONREG_REF_N}/n)), SE = bootstrap SE of the mean "
+          f"paired per-item difference x100 ({QA_BOOT_B} resamples, seed {QA_BOOT_SEED}); room size has no B0 floor (uncovered)\n")
+    print("| family | n | m | candidate | v1.1 | diff vs v1.1 (unrounded) | SE | a | v1.1 floor | B0 | diff vs B0 (unrounded) | SE | a | B0 floor | verdict |")
+    print("|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|")
     t4ii = True
+    fam_rows = []
     for cat in sorted(FAMILY_N):
         n = V.agg["per_category"][cat]["n"]
         m = margin(n)
         assert m == NONREG_TABLE_M[cat], (cat, n, m, NONREG_TABLE_M[cat])
-        d = C.agg["per_category"][cat]["score_pct"] - V.agg["per_category"][cat]["score_pct"]
-        ok = round(d, 9) >= -m
-        raw_ok = round(C.raw_cat[cat] - V.raw_cat[cat], 9) >= -m
-        t4ii &= ok
+        res = {}
+        for ref, R in (("v11", V), ("b0", B)):
+            diff = C.agg["per_category"][cat]["score_pct"] - R.agg["per_category"][cat]["score_pct"]
+            rawd = C.raw_cat[cat] - R.raw_cat[cat]
+            d = np.array([100.0 * (C.score[q] - R.score[q]) for q in by_cat[cat]])
+            se = boot_se(d)
+            se_a = float(d.std(ddof=1) / math.sqrt(len(d)))
+            allow = qa_allowance(m, se)
+            gated = not (ref == "b0" and cat in UNCOVERED_FAMILIES)
+            ok = round(diff + allow, 9) >= 0
+            notes = []
+            if (round(rawd + allow, 9) >= 0) != ok:
+                notes.append("unrounded decides differently")
+            if (round(diff + qa_allowance(m, se_a), 9) >= 0) != ok:
+                notes.append("analytic SE decides differently")
+            if ok and round(diff + m, 9) < 0:
+                notes.append("below the bare margin; passes on the noise allowance")
+            res[ref] = dict(diff=diff, rawd=rawd, se=se, se_analytic=se_a, allow=allow, gated=gated, ok=ok, notes=notes)
+            if gated:
+                t4ii &= ok
+        rv, rb = res["v11"], res["b0"]
+        def cell(r):
+            if not r["gated"]:
+                return "reported only (uncovered)"
+            return ("PASS" if r["ok"] else "FAIL") + (f" ({'; '.join(r['notes'])})" if r["notes"] else "")
+        fam_ok = rv["ok"] and (rb["ok"] or not rb["gated"])
+        fam_rows.append((cat, fam_ok, rv, rb))
         print(f"| {cat} | {n} | {m} | {C.agg['per_category'][cat]['score_pct']:.2f} | {V.agg['per_category'][cat]['score_pct']:.2f} | "
-              f"{d:+.2f} | {'PASS' if ok else 'FAIL'}{'' if raw_ok == ok else ' (BOUNDARY NOTE: unrounded decides differently)'} |")
-    print(f"\nT4(ii): {'PASS' if t4ii else 'FAIL'} (the formula reproduces the design table's m for all nine families)")
-    if "b0" in arms:
-        B = arms["b0"]
-        dm = C.raw_micro - B.raw_micro  # eval_g3_gate.gate_r0_dev subtracts unrounded item means
-        print(f"- Flag [design 400-401]: micro {C.raw_micro:.4f} - B0 {B.raw_micro:.4f} = {dm:+.4f} "
-              f"(macro diff {C.agg['official_pct'] - B.agg['official_pct']:+.4f}) -> "
-              f"{'FLAG: expect no QA WIN over B0; the orchestrator decides whether downstream waits' if dm < MICRO_FLAG_PP else 'no flag'}")
-    else:
-        print("- Flag [design 400-401]: PENDING (no B0 predictions given)")
-    ver = {"iii": load_verdict(a.geom_verdict, "gate_v2_geom_verdict", C.identity, V.identity),
-           "iv": load_verdict(a.slot_verdict, "gate_v2_slot_verdict", C.identity, V.identity)}
-    print(f"- T4(iii) geometry [design 377-393]: {ver['iii'][0]} ({ver['iii'][1]})")
-    print(f"- T4(iv) slot use [design 395-398]: {ver['iv'][0]} ({ver['iv'][1]})")
+              f"{rv['diff']:+.2f} ({rv['rawd']:+.4f}) | {rv['se']:.2f} | {rv['allow']:.2f} | {cell(rv)} | {B.agg['per_category'][cat]['score_pct']:.2f} | "
+              f"{rb['diff']:+.2f} ({rb['rawd']:+.4f}) | {rb['se']:.2f} | {rb['allow']:.2f} | {cell(rb)} | {'PASS' if fam_ok else 'FAIL'} |")
+    fam_fail = []
+    for c, ok, rv, rb in fam_rows:
+        if not ok:
+            floors = (["v1.1"] if not rv["ok"] else []) + (["B0"] if (rb["gated"] and not rb["ok"]) else [])
+            fam_fail.append(f"{c} ({' and '.join(floors)} floor)")
+    print(f"\nT4(ii) v2.1: {'PASS' if t4ii else 'FAIL on ' + ', '.join(fam_fail)} "
+          f"(the formula reproduces the design table's m for all nine families)")
+    dm = C.raw_micro - B.raw_micro  # eval_g3_gate.gate_r0_dev subtracts unrounded item means
+    print(f"- Flag [design 400-401]: micro {C.raw_micro:.4f} - B0 {B.raw_micro:.4f} = {dm:+.4f} "
+          f"(macro diff {C.agg['official_pct'] - B.agg['official_pct']:+.4f}) -> "
+          f"{'FLAG: expect no QA WIN over B0; the orchestrator decides whether downstream waits' if dm < MICRO_FLAG_PP else 'no flag'}")
+    ver = {"iii": load_verdict(a.geom_verdict, GEOM_VERDICT_KIND, C.identity, V.identity),
+           "iv": load_verdict(a.slot_verdict, SLOT_VERDICT_KIND, C.identity, V.identity)}
+    print(f"- T4(iii) geometry [design 377-393 as amended, addendum A1]: {ver['iii'][0]} ({ver['iii'][1]})")
+    print(f"- T4(iv) slot use [design 395-398, unchanged]: {ver['iv'][0]} ({ver['iv'][1]})")
     v3, v4 = ver["iii"][0], ver["iv"][0]
 
-    # ---- outcome -> action (design 403-410) ----
-    print("\n## Outcome -> action [design 403-410]\n")
-    row, why, prov = None, "", False
-    if "FAIL" in (v3, v4):
-        row, why = 5, f"T4(iii)={v3} T4(iv)={v4}"
-    elif not t3_pass:
-        if "parent" not in arms:
-            why = "T3 fails; the row-2/row-3 split needs the Stage-2 parent's reading (--parent)"
-        else:
-            P = {c["id"]: c for c in T3["parent"]}
-            shared, opposite, passed = [], [], []
-            for c in t3_fail:
-                pc = P[c["id"]]
-                if pc["verdict"] == "FAIL" and pc["direction"] == c["direction"] and c["direction"] in ("above", "below"):
-                    shared.append(c["id"])
-                elif pc["verdict"] == "FAIL":
-                    opposite.append(f"{c['id']} (candidate {c['direction']}, parent {pc['direction']})")
-                else:
-                    passed.append(c["id"])
-            row = 2 if len(shared) == len(t3_fail) else 3
-            unlisted = [c["id"] + " " + c["direction"] for c in t3_fail if (c["id"], c["direction"]) not in ROW2_LISTED]
-            why = (f"failed: {[c['id'] + ' ' + c['direction'] for c in t3_fail]}; parent fails in the same direction: {shared}; "
-                   f"parent passes: {passed}; parent fails in another direction or undefined: {opposite}"
-                   + (f"; failed statistics not named in row 2's list: {unlisted}" if unlisted else ""))
-            prov = v3 != "PASS" or v4 != "PASS"
-        if not (t4i and t4ii):
-            why += "; T4(i)/(ii) also fail"
-    elif not (t4i and t4ii):
-        row, why = 4, f"T4(i)={'PASS' if t4i else 'FAIL'} T4(ii)={'PASS' if t4ii else 'FAIL'}"
-        prov = v3 != "PASS" or v4 != "PASS"
-    elif v3 == "PASS" and v4 == "PASS":
-        row, why = 1, "every condition holds, with geometry and slot verdicts bound to this candidate's bundle"
-    else:
-        why = f"T3, T4(i) and T4(ii) pass; T4(iii)={v3} T4(iv)={v4}"
+    # ---- outcome -> action (addendum A3) ----
+    print("\n## Outcome -> action [addendum A3.1]\n")
+    hs_fail = ([f"T3 ({', '.join(c['id'] + ' ' + c['direction'] for c in t3_fail)})"] if t3_fail else []) \
+        + ([] if t4i else ["T4(i)"]) + ([] if t4ii else [f"T4(ii) ({', '.join(fam_fail)})"])
+    row, why = decide_outcome(hs_fail, v3, v4)
     if row is None:
-        print(f"OUTCOME: PENDING ({why})")
+        print(f"OUTCOME: {tag}PENDING ({why}). Re-run a missing or INVALID geometry or slot job once under a new label (addendum A3.2).")
     else:
-        cond, ax, ay = ACTIONS[row]
-        if row == 3:
-            cond += " (read as: a failed statistic the parent does not fail in the same direction; see the list)"
-        tag = "PROVISIONAL " if prov else ""
-        print(f"OUTCOME: {tag}row {row} \"{cond}\" ({why})\n- Under {ax}\n- Under {ay}")
-        if prov:
-            print(f"- PROVISIONAL: T4(iii)={v3} T4(iv)={v4}; a FAIL there would make it row 5 (do not seal).")
+        name, cond, act = OUTCOMES[row]
+        print(f"OUTCOME: {tag}{row} {name}: {cond} ({why})\n- Action: {act}")
+    if t3_fail and "parent" in arms:  # the old row-2 criterion, diagnostic only (addendum A3.3)
+        P = {c["id"]: c for c in T3["parent"]}
+        shared = [c["id"] + " " + c["direction"] for c in t3_fail
+                  if P[c["id"]]["verdict"] == "FAIL" and P[c["id"]]["direction"] == c["direction"] and c["direction"] in ("above", "below")]
+        new = [c["id"] + " " + c["direction"] for c in t3_fail if (c["id"] + " " + c["direction"]) not in shared]
+        print(f"- Diagnostic only (addendum A3.3): failed T3 statistics the old Stage-2 parent 5529a5a3 also fails in the same "
+              f"direction: {shared}; not shared: {new}")
 
 
 if __name__ == "__main__":
################ diff -u geom_compare.py geom_compare_v2_1.py
--- geom_compare.py	2026-12-01 07:28:42.408967844 -0500
+++ geom_compare_v2_1.py	2026-12-01 10:48:24.782504145 -0500
@@ -1,32 +1,65 @@
-"""T4(iii) geometry non-regression: candidate vs v1.1 (design_s3_redo_v2.md 5.5 (iii), lines 377-393).
+"""T4(iii) geometry non-regression, v2.1: candidate vs v1.1 with a noise allowance (addendum A1).
 
-Applies eval_g3_gate.py's own tolerances (DEFAULT_THRESHOLDS, lines 48-57, read from the file with ast.literal_eval)
-and its comparison rule (lines 286-297: a metric regresses when worse_sign * (current - reference) > tol). Latency is
-reported, not gated (design 389). The Stage-2 parent's reading, when given, is printed beside it (design 388).
-
-Usage: python3 -B -I geom_compare.py --candidate <geom_summary.json> --v11 <geom_summary.json> [--parent <geom_summary.json>]
-                                    [--gate-script eval_g3_gate.py] [--out geom_verdict.json]
-geom_summary.json is written by the geom job (gate_job_body.sh) next to geom_k1_heldout.json and geom_hab90.json.
+Specification: reports/design_s3_redo_v2.md 5.5 (iii) (design 377-393) as amended by
+reports/design_s3_redo_v2_1_gate_addendum.md, rules A1.1-A1.6 (each constant below cites its rule tag).
+
+Rule (A1.1, A1.2): for each gated metric k with worse-sign s_k and tolerance tol_k (eval_g3_gate.py DEFAULT_THRESHOLDS,
+read from the file as v2 does), let w_k = s_k * (candidate_k - v11_k) from the reported values (as v2), and SE_k the
+bootstrap standard error of the mean paired per-unit difference s_k * (candidate_u - v11_u) over the units (K1-heldout:
+the 53 clips, matched by capture_id; Hab90: the 20 episodes, matched by episode_id).
+The allowance is a_k = min(max(tol_k, 2 * SE_k), 2 * tol_k); metric k FAILS iff w_k - a_k > 1e-12 (the float slack of v2's
+reading 11). Equivalently: fail iff (w > tol and w > 2 SE) or w > 2 tol.
+Validity (A1.3): both gated arms must have per-unit values for every metric (K1 per_clip in geom_k1_heldout.json; Hab90
+per-episode rows in geom_hab90_per_episode.json, written by gate_job_body_v2_1.sh), 53 clips and 20 episodes, no duplicate
+unit ids, the same unit ids, the same units with finite values for each metric, and per-unit values that reproduce the
+arm's reported value (K1: mean of finite per-clip values within 1e-9; Hab90: nanmean rounded to 5 decimals, exactly).
+A candidate with no finite value on a unit where v1.1 has one FAILS that metric (coverage loss is damage, not missing data).
+Anything else, including an unreadable or malformed file, makes the verdict INVALID (with --out, the INVALID verdict is
+still written), so the outcome stays PENDING and the job is re-run once (A3.2).
+Fallback (A1.4), only with --fallback-tolerance-only (to be used only after a v2.1 re-run failed to produce Hab90
+per-episode values): a Hab90 metric without per-episode values is judged by its tolerance alone (a_k = tol_k, the v2 rule),
+never with an unmeasured allowance. Missing K1 per-clip values stay INVALID (their coverage cannot be verified).
+Latency is reported, not gated (design 389). The Stage-2 parent's reading, when given, is printed beside it (design 388).
+
+Usage: python3 -B -I geom_compare_v2_1.py --candidate-dir D --v11-dir D [--parent-dir D] [--gate-script eval_g3_gate.py]
+                                         [--out geom_verdict.json] [--fallback-tolerance-only]
+Each D holds geom_summary.json, geom_k1_heldout.json and (v2.1 jobs) geom_hab90_per_episode.json.
 """
 import argparse
 import ast
 import json
 import math
-import sys
+import traceback
 from pathlib import Path
 
+import numpy as np
+
 DEFAULT_GATE = "/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r0dev_eval/code/spatial_v2/eval_g3_gate.py"
 V11_SHA = "9d0dbf456b7ee47ead5dab1410967b0ae8f9a26283ef7ba61e5f45c8f00c77ad"
 K1_CLIPS, HAB_FRAMES, HAB_EPISODES = 53, 100, 20   # design 377: K1-heldout 53 captures; Hab90 100 frames in 20 episodes
-GATED = ("k1_rot_med_deg", "k1_absrel", "k1_delta1", "hab90_fovfix_absrel", "hab90_fovfix_delta1")
+FLOAT_SLACK = 1e-12                                 # receipt reading 11 (absorbs float error only)
+SE_MULT = 2.0                                       # addendum A1.1: "more than twice the standard error"
+CAP_MULT = 2.0                                      # addendum A1.2: allowance never above twice the tolerance
+BOOT_B = 10000                                      # addendum A1.1: bootstrap resamples
+BOOT_SEED = 20261201                                # addendum A1.1: fixed generator seed (numpy default_rng), one fresh generator per metric
+K1_MEAN_TOL = 1e-9                                  # addendum A1.3: per-clip mean must reproduce the reported K1 value
+# (key, worse_sign, threshold key, per-unit source, per-unit field): eval_g3_gate.py 286-292; design 379-385
+CHECKS = (
+    ("k1_rot_med_deg", +1, "geom_rot_med_tol_deg", "k1", "rot_med_deg"),
+    ("k1_absrel", +1, "geom_absrel_tol", "k1", "absrel"),
+    ("k1_delta1", -1, "geom_delta1_tol", "k1", "delta1"),
+    ("hab90_fovfix_absrel", +1, "geom_absrel_tol", "hab", "absrel"),
+    ("hab90_fovfix_delta1", -1, "geom_delta1_tol", "hab", "delta1"),
+)
+N_UNITS = {"k1": K1_CLIPS, "hab": HAB_EPISODES}
 
 
 def isnum(x):
     return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
 
 
-def num(x):
-    return f"{float(x):.5f}" if isinstance(x, (int, float)) else str(x)
+def num(x, f="{:.5f}"):
+    return f.format(float(x)) if isnum(x) else str(x)
 
 
 def gate_thresholds(path):
@@ -37,71 +70,209 @@
     raise SystemExit(f"DEFAULT_THRESHOLDS not found in {path}")
 
 
-def main():
-    ap = argparse.ArgumentParser()
-    ap.add_argument("--candidate", required=True)
-    ap.add_argument("--v11", required=True)
-    ap.add_argument("--parent", default=None)
-    ap.add_argument("--gate-script", default=DEFAULT_GATE)
-    ap.add_argument("--out", default=None)
-    a = ap.parse_args()
-    th = gate_thresholds(a.gate_script)
-    # (key, worse_sign, tolerance): eval_g3_gate.py lines 286-292; design 379-385
-    checks = (
-        ("k1_rot_med_deg", +1, th["geom_rot_med_tol_deg"]),      # K1 rot_med <= +0.5 deg
-        ("k1_absrel", +1, th["geom_absrel_tol"]),                # K1 absrel <= +0.005
-        ("k1_delta1", -1, th["geom_delta1_tol"]),                # K1 delta1 >= -0.005
-        ("hab90_fovfix_absrel", +1, th["geom_absrel_tol"]),      # Hab90 fovfix absrel <= +0.005
-        ("hab90_fovfix_delta1", -1, th["geom_delta1_tol"]),      # Hab90 fovfix delta1 >= -0.005
-    )
-    S = {k: json.loads(Path(p).read_text()) for k, p in (("candidate", a.candidate), ("v11", a.v11), ("parent", a.parent)) if p}
-    cur, ref = S["candidate"]["current"], S["v11"]["current"]
-    invalid = []
+def load_arm(d, problems, name):
+    """Summary plus per-unit values: {'k1': {capture_id: row}, 'hab': {episode_id: fovfix row}} (None when absent)."""
+    d = Path(d)
+    s = json.loads((d / "geom_summary.json").read_text())
+    if not isinstance(s.get("current"), dict):
+        raise ValueError(f"{name}: geom_summary.json has no 'current' mapping")
+    units = {"k1": None, "hab": None}
+    k1p = d / "geom_k1_heldout.json"
+    if k1p.is_file():
+        pc = json.loads(k1p.read_text())["native_k1_heldout"].get("per_clip") or []
+        if not all(isinstance(r, dict) and isinstance(r.get("capture_id"), str) for r in pc):
+            problems.append(f"{name}: K1 per_clip rows without a string capture_id")
+        ids = [str(r.get("capture_id")) for r in pc if isinstance(r, dict)]
+        if len(set(ids)) != len(ids):
+            problems.append(f"{name}: duplicate capture_id in K1 per_clip")
+        units["k1"] = {str(r.get("capture_id")): r for r in pc if isinstance(r, dict)}
+    hp = d / "geom_hab90_per_episode.json"
+    if hp.is_file():
+        pe = json.loads(hp.read_text())
+        if pe.get("receipt_reproduced") is not True:
+            problems.append(f"{name}: Hab90 per-episode file did not reproduce its receipt: {pe.get('problems')}")
+        eps = pe.get("episodes") or []
+        good = [e for e in eps if isinstance(e, dict) and type(e.get("episode_id")) is int and isinstance(e.get("fovfix"), dict)]
+        if len(good) != len(eps):
+            problems.append(f"{name}: Hab90 per-episode rows with a non-integer episode_id or no fovfix mapping")
+        ids = [e["episode_id"] for e in good]
+        if len(set(ids)) != len(ids):
+            problems.append(f"{name}: duplicate episode_id in the Hab90 per-episode file")
+        units["hab"] = {e["episode_id"]: e["fovfix"] for e in good}
+    for src in ("k1", "hab"):  # metric fields must be numbers; NaN is allowed, anything else is malformed (A1.3)
+        for u, r in (units[src] or {}).items():
+            for _, _, _, s2, fld in CHECKS:
+                v = r.get(fld) if s2 == src else 0.0
+                if s2 == src and not (isinstance(v, (int, float)) and not isinstance(v, bool)):
+                    problems.append(f"{name}: {src} unit {u} has a malformed {fld} ({v!r})")
+    return s, units
+
+
+def validate_units(name, s, units, problems):
+    """A1.3: per-unit values must reproduce the arm's reported values; a mismatch makes the verdict INVALID."""
+    cur = s["current"]
+    for src in ("k1", "hab"):
+        if units[src] is not None and len(units[src]) != N_UNITS[src]:
+            problems.append(f"{name}: {src} per-unit file has {len(units[src])} units, expected {N_UNITS[src]}")
+    for key, _, _, src, fld in CHECKS:
+        if units[src] is None or not isnum(cur.get(key)):  # a missing reported value is already INVALID
+            continue
+        vals = [float(r[fld]) for r in units[src].values() if isinstance(r, dict) and isnum(r.get(fld))]
+        if not vals:
+            problems.append(f"{name}: no finite per-unit {fld} for {key}")
+            continue
+        if src == "k1":
+            if abs(float(np.mean(vals)) - float(cur[key])) > K1_MEAN_TOL:
+                problems.append(f"{name}: K1 per-clip mean of {fld} does not reproduce the reported {key}")
+        elif round(float(np.nanmean(vals)), 5) != cur[key]:
+            problems.append(f"{name}: Hab90 per-episode nanmean of {fld} ({round(float(np.nanmean(vals)), 5)}) != reported {key} ({cur[key]})")
+
+
+def finite_ids(units, src, fld):
+    return {u for u, r in units[src].items() if isinstance(r, dict) and isnum(r.get(fld))}
+
+
+def paired(units_c, units_v, src, fld, sign):
+    """Paired per-unit differences sign * (candidate - v1.1). Returns (array or None, reason, invalid?)."""
+    uc, uv = units_c[src], units_v[src]
+    if uc is None or uv is None:
+        return None, "per-unit values missing for " + ("candidate" if uc is None else "v1.1"), False
+    if set(uc) != set(uv):
+        return None, f"candidate and v1.1 unit ids differ ({len(set(uc) ^ set(uv))} not shared)", True
+    fc, fv = finite_ids(units_c, src, fld), finite_ids(units_v, src, fld)
+    if fc < fv:  # the candidate gives no finite value on units where v1.1 does: damage, not missing data (A1.3)
+        return None, f"COVERAGE_LOSS: candidate has no finite {fld} on {len(fv - fc)} units where v1.1 has one", True
+    if fc != fv:
+        return None, f"units with finite {fld} differ between candidate ({len(fc)}) and v1.1 ({len(fv)})", True
+    d = [sign * (float(uc[u][fld]) - float(uv[u][fld])) for u in sorted(fc)]
+    if len(d) < 2:
+        return None, f"fewer than 2 units with finite {fld}", True
+    return np.asarray(d, dtype=np.float64), "", False
+
+
+def boot_se(d):
+    rng = np.random.default_rng(BOOT_SEED)
+    idx = rng.integers(0, len(d), size=(BOOT_B, len(d)))
+    return float(d[idx].mean(axis=1).std(ddof=1))
+
+
+def compare(a, th):
+    invalid, reasons, rows, notes = [], [], [], []
+    S, U = {}, {}
+    for k, p in (("candidate", a.candidate_dir), ("v11", a.v11_dir)):
+        S[k], U[k] = load_arm(p, invalid, k)
+    if a.parent_dir:  # the parent is reported only: its read errors are notes, never a reason to invalidate
+        try:
+            S["parent"], U["parent"] = load_arm(a.parent_dir, notes, "parent")
+        except Exception as e:
+            notes.append(f"parent could not be read ({type(e).__name__}: {e}); not shown")
     if S["v11"].get("bundle_sha256") != V11_SHA:
         invalid.append(f"v1.1 summary is for bundle {S['v11'].get('bundle_sha256')}, not {V11_SHA}")
-    for k in ("candidate", "v11"):  # validity of the two gated readings (the parent is reported only)
+    for k in ("candidate", "v11"):  # validity of the two gated readings
         s = S[k]
         if (s.get("k1_num_clips"), s.get("hab90_num_frames"), s.get("hab90_num_episodes")) != (K1_CLIPS, HAB_FRAMES, HAB_EPISODES):
             invalid.append(f"{k}: cohort {s.get('k1_num_clips')} K1 clips / {s.get('hab90_num_frames')} Hab90 frames / "
                            f"{s.get('hab90_num_episodes')} episodes, expected {K1_CLIPS}/{HAB_FRAMES}/{HAB_EPISODES}")
-        bad = [m for m in GATED if not isnum(s["current"].get(m))]
+        bad = [c[0] for c in CHECKS if not isnum(s["current"].get(c[0]))]
         if bad:
             invalid.append(f"{k}: non-finite or missing {bad}")
-    print("# T4(iii) geometry non-regression (design 377-393; tolerances eval_g3_gate.py 48-57, rule 286-297)\n")
-    print(f"- tolerances read from {a.gate_script}: rot {th['geom_rot_med_tol_deg']} deg, absrel {th['geom_absrel_tol']}, delta1 {th['geom_delta1_tol']}")
+        validate_units(k, s, U[k], invalid)
+    print(f"- tolerances read from {a.gate_script}: rot {th['geom_rot_med_tol_deg']} deg, absrel {th['geom_absrel_tol']}, "
+          f"delta1 {th['geom_delta1_tol']}")
+    print(f"- rule A1.1: fail iff worse_by > a, a = min(max(tol, {SE_MULT:g} x SE), {CAP_MULT:g} x tol); SE = bootstrap SE of the mean "
+          f"paired per-unit difference ({BOOT_B} resamples, seed {BOOT_SEED}); tolerance-only fallback for missing Hab90 per-episode values "
+          f"{'ON (A1.4)' if a.fallback_tolerance_only else 'off'}")
     for k, s in S.items():
-        print(f"- {k}: label {s.get('label')} job {s.get('job')} bundle {str(s.get('bundle_sha256'))[:16]}... "
-              f"K1 clips {s.get('k1_num_clips')} Hab90 frames {s.get('hab90_num_frames')} heads_trained {s.get('k1_heads_trained')}")
-    hdr = "| metric | allowed change | candidate | v1.1 | change | verdict |" + (" parent |" if "parent" in S else "")
-    print("\n" + hdr)
-    print("|---|---|---:|---:|---:|---|" + ("---:|" if "parent" in S else ""))
-    reasons, rows = [], []
-    for key, sign, tol in checks:
+        print(f"- {k}: label {s.get('label')} job {s.get('job')} body {s.get('body', 'gate_job_body (v2)')} bundle "
+              f"{str(s.get('bundle_sha256'))[:16]}... K1 clips {s.get('k1_num_clips')} (per-clip {'yes' if U[k]['k1'] else 'no'}) "
+              f"Hab90 frames {s.get('hab90_num_frames')} (per-episode {'yes' if U[k]['hab'] else 'no'}) heads_trained {s.get('k1_heads_trained')}")
+    print("\n| metric | tol | candidate | v1.1 | worse by | SE (boot / analytic, n) | SE source | allowance a | verdict |"
+          + (" parent |" if "parent" in S else ""))
+    print("|---|---:|---:|---:|---:|---|---|---:|---|" + ("---:|" if "parent" in S else ""))
+    cur, ref = S["candidate"]["current"], S["v11"]["current"]
+    for key, sign, thk, src, fld in CHECKS:
+        tol = float(th[thk])
         c, r = cur.get(key), ref.get(key)
-        ok_vals = all(isnum(x) for x in (c, r))
-        ch = (float(c) - float(r)) if ok_vals else None
-        if not ok_vals:
+        ok_vals = isnum(c) and isnum(r)
+        w = sign * (float(c) - float(r)) if ok_vals else None
+        d, why, bad_units = paired(U["candidate"], U["v11"], src, fld, sign)
+        se_b = se_a = None
+        n_units = 0
+        if d is not None:
+            n_units = len(d)
+            se_b, se_a = boot_se(d), float(d.std(ddof=1) / math.sqrt(len(d)))
+            se_src = f"paired per-{'clip' if src == 'k1' else 'episode'}"
+        elif why.startswith("COVERAGE_LOSS"):
+            se_src = "coverage loss"
+        elif bad_units:
+            invalid.append(f"{key}: {why}")
+            se_src = f"INVALID ({why})"
+        elif src == "hab" and a.fallback_tolerance_only:
+            se_src = f"none ({why}); tolerance only (A1.4 fallback)"
+            notes.append(f"{key}: {why}; judged by its tolerance alone (A1.4, --fallback-tolerance-only)")
+        else:
+            invalid.append(f"{key}: {why}; re-run the geometry job once with gate_job_body_v2_1.sh under a new label (A1.4, A3.2)")
+            se_src = f"INVALID ({why})"
+        allow = tol if se_b is None else min(max(tol, SE_MULT * se_b), CAP_MULT * tol)
+        if not ok_vals or se_src.startswith("INVALID"):
             verdict = "INVALID"
-        elif sign * ch - tol > 1e-12:  # eval_g3_gate.py 296 rule; 1e-12 absorbs float error only, so a change of exactly the tolerance passes
+        elif se_src == "coverage loss":
+            verdict = "FAIL"
+            reasons.append(f"{key}: {why}")
+        elif w - allow > FLOAT_SLACK:
             verdict = "FAIL"
-            reasons.append(f"{key} regressed: {c} vs v1.1 {r} (tol {tol})")
+            reasons.append(f"{key} regressed by {w:.6f} > allowance {allow:.6f} (tol {tol}, SE {se_b})")
         else:
             verdict = "PASS"
-        allowed = f"{'<= +' if sign > 0 else '>= -'}{tol}"
+        note = ""
+        if verdict in ("PASS", "FAIL") and se_a is not None:  # would the analytic SE decide differently?
+            alt = "FAIL" if w - min(max(tol, SE_MULT * se_a), CAP_MULT * tol) > FLOAT_SLACK else "PASS"
+            if alt != verdict:
+                note = f" BOUNDARY NOTE: the analytic SE gives {alt}"
+        if verdict == "PASS" and w - tol > FLOAT_SLACK:
+            note += " (fails v2's tolerance-only rule; passes on the noise allowance)"
         par = S["parent"]["current"].get(key) if "parent" in S else None
-        rows.append({"metric": key, "candidate": c, "v11": r, "change": ch, "allowed": allowed, "verdict": verdict, "parent": par})
-        print(f"| {key} | {allowed} | {num(c)} | {num(r)} | {'n/a' if ch is None else f'{ch:+.5f}'} | {verdict} |"
-              + (f" {num(par)} |" if "parent" in S else ""))
+        rows.append({"metric": key, "candidate": c, "v11": r, "worse_by": w, "tol": tol, "se_boot": se_b, "se_analytic": se_a,
+                     "n_units": n_units, "se_source": se_src, "allowance": allow, "verdict": verdict, "parent": par, "note": note.strip()})
+        se_txt = "n/a" if se_b is None else (f"{se_b:.6f} / {se_a:.6f}, n={n_units}" if se_a is not None else f"{se_b:.6f}")
+        print(f"| {key} | {tol:g} | {num(c)} | {num(r)} | {'n/a' if w is None else f'{w:+.6f}'} | {se_txt} | {se_src} | "
+              f"{allow:.6f} | {verdict}{note} |" + (f" {num(par)} |" if "parent" in S else ""))
     lat = {k: s["current"].get("latency_p95_ms") for k, s in S.items()}
     print(f"\nLatency (K1 batch-1 p95 ms, reported, not gated; design 389; script limit {th['latency_max_p95_ms']}): "
           + ", ".join(f"{k} {v}" for k, v in lat.items()))
+    for n in notes:
+        print(f"- note: {n}")
+    return S, invalid, reasons, rows, notes, lat
+
+
+def main():
+    ap = argparse.ArgumentParser()
+    ap.add_argument("--candidate-dir", required=True)
+    ap.add_argument("--v11-dir", required=True)
+    ap.add_argument("--parent-dir", default=None)
+    ap.add_argument("--gate-script", default=DEFAULT_GATE)
+    ap.add_argument("--out", default=None)
+    ap.add_argument("--fallback-tolerance-only", action="store_true",
+                    help="A1.4: judge Hab90 metrics without per-episode values by the tolerance alone; only after a v2.1 re-run failed to give them")
+    a = ap.parse_args()
+    th = gate_thresholds(a.gate_script)
+    print("# T4(iii) geometry non-regression, v2.1 (design 377-393 as amended by addendum A1)\n")
+    S, invalid, reasons, rows, notes, lat = {}, [], [], [], [], {}
+    try:
+        S, invalid, reasons, rows, notes, lat = compare(a, th)
+    except Exception as e:  # A1.3: an unreadable or malformed input is INVALID, never a crash without a verdict
+        invalid = [f"inputs could not be read: {type(e).__name__}: {e}"]
+        print(traceback.format_exc(limit=2))
     verdict = "INVALID" if invalid else ("FAIL" if reasons else "PASS")
-    print(f"\nT4(iii): {verdict}" + (f" ({'; '.join(invalid + reasons)})" if (invalid or reasons) else ""))
-    res = {"kind": "gate_v2_geom_verdict", "verdict": verdict, "reasons": invalid + reasons, "rows": rows, "latency_p95_ms": lat,
-           "candidate_bundle_sha256": S["candidate"].get("bundle_sha256"), "v11_bundle_sha256": S["v11"].get("bundle_sha256"),
+    print(f"\nT4(iii) v2.1: {verdict}" + (f" ({'; '.join(invalid + reasons)})" if (invalid or reasons) else ""))
+    res = {"kind": "gate_v2_1_geom_verdict", "rule": "addendum A1.1-A1.4", "verdict": verdict, "reasons": invalid + reasons,
+           "rows": rows, "notes": notes, "latency_p95_ms": lat, "fallback_tolerance_only": a.fallback_tolerance_only,
+           "fallback_used": any("tolerance only" in str(r.get("se_source")) for r in rows),
+           "candidate_bundle_sha256": S.get("candidate", {}).get("bundle_sha256"), "v11_bundle_sha256": S.get("v11", {}).get("bundle_sha256"),
            "parent_bundle_sha256": S["parent"].get("bundle_sha256") if "parent" in S else None,
            "tolerances": {k: th[k] for k in ("geom_rot_med_tol_deg", "geom_absrel_tol", "geom_delta1_tol")},
-           "inputs": {"candidate": a.candidate, "v11": a.v11, "parent": a.parent}}
+           "constants": {"SE_MULT": SE_MULT, "CAP_MULT": CAP_MULT, "BOOT_B": BOOT_B, "BOOT_SEED": BOOT_SEED},
+           "inputs": {"candidate": a.candidate_dir, "v11": a.v11_dir, "parent": a.parent_dir}}
     if a.out:
         Path(a.out).write_text(json.dumps(res, indent=2) + "\n")
         print(f"verdict written to {a.out}")
################ diff -u gate_verdict.sh gate_verdict_v2_1.sh
--- gate_verdict.sh	2026-12-01 07:28:42.409967840 -0500
+++ gate_verdict_v2_1.sh	2026-12-01 10:50:01.527199071 -0500
@@ -1,23 +1,47 @@
 #!/usr/bin/env bash
-# Full T3/T4 verdict for one candidate, from results already on GCS (run on Trinity; CPU; about 1 minute).
-#   bash gate_verdict.sh <label> <candidate_weights_sha256> <candidate_r0dev_eval_gcs_dir>
+# Full v2.1 T3/T4 verdict for one candidate, from results already on GCS (run on Trinity; CPU; about 1 minute).
+#   bash gate_verdict_v2_1.sh <label> <candidate_weights_sha256> <candidate_r0dev_eval_gcs_dir> [geom_label] [slot_label]
 # <candidate_r0dev_eval_gcs_dir>: the candidate's R0-dev evaluation output (orchard_eval_qa_launch.sh GCS_OUT_URI, holding
 #   exactly one eval7_receipts_*.tar), e.g. gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201/<arm>.
-# Reads gate_v2/<label>/{geom,slot}/ and the references gate_v2/{v11_9d0dbf45,s2parent_5529a5a3}/{geom,slot}/ plus the
-# references' R0-dev predictions (eval_r0dev_20261201/{v11_9d0dbf45,s2parent_5529a5a3,b0_prefill32}). Every invocation
-# downloads into a fresh directory logs/gate_v2/verdict_<label>/<UTC time>/ (small files only, no weights), uses only
-# verdicts produced in that invocation, and exits non-zero if a required step fails. Output: <dir>/verdict.md.
+# geom_label / slot_label (default: label): the labels whose gate_v2/<label>/geom_v2_1/ and gate_v2/<label>/slot/ hold the
+#   candidate's geometry and slot results, so that one re-run of a missing or INVALID check under <label>_r2 (addendum
+#   A3.2) combines with the other check's original result. Every verdict is bound to the candidate's weights sha, and the
+#   attempts recorded for that sha (logs/gate_v2/reservations_v2_1/sha_<sha16>__<kind>/) are printed.
+# FALLBACK_TOLERANCE_ONLY=1 passes --fallback-tolerance-only to geom_compare_v2_1.py (addendum A1.4: only after a v2.1
+#   geometry re-run failed to give Hab90 per-episode values; those metrics are then judged by their tolerance alone).
+# Rules: reports/design_s3_redo_v2_1_gate_addendum.md (A1 geometry; A2 per-family floors vs v1.1 and B0; A3 outcomes;
+#   A4.6 counting no-stratum share). Differences from gate_verdict.sh:
+#   - geometry: the candidate's gate_v2/<geom_label>/geom_v2_1/, or, only when that is confirmed absent, its v2
+#     gate_v2/<geom_label>/geom/ (no Hab90 per-episode values: INVALID unless FALLBACK_TOLERANCE_ONLY=1); v1.1's reference
+#     is pinned to its v2.1 re-run gate_v2/v11_9d0dbf45/geom_v2_1/ (job 178441, addendum A1.6); the parent is reported only.
+#     A listing or download error stops the script (re-run it); a per-unit file confirmed absent is passed on as missing,
+#     which geom_compare_v2_1.py reports as INVALID.
+#   - slot: unchanged rule (slot_compare.py on gate_v2/<slot_label>/slot/).
+#   - read-out: gate_readout_v2_1.py; B0's R0-dev predictions are required (they gate T4(ii)). If the candidate's
+#     predictions cannot be fetched or read, the read-out still decides on T4(iii)/(iv) alone (outcome 2 or PENDING).
+#   - a crash in a comparison script leaves that check PENDING and the read-out still runs (addendum A3.2).
+# Every invocation downloads into a fresh directory logs/gate_v2/verdict_v2_1_<label>/<UTC time>/ (small files only, no
+# weights) and uses only verdicts produced in that invocation. Output: <dir>/verdict.md.
 set -euo pipefail
 LABEL="${1:?label}"; CSHA="${2:?candidate sha256}"; CAND_R0="${3:?candidate R0-dev eval dir}"
+GLABEL="${4:-${LABEL}}"; SLABEL="${5:-${LABEL}}"
 [[ "${CSHA}" =~ ^[0-9a-f]{64}$ ]] || { echo "FATAL: candidate sha256 must be 64 hex" >&2; exit 2; }
+for l in "${LABEL}" "${GLABEL}" "${SLABEL}"; do [[ "${l}" =~ ^[A-Za-z0-9_]+$ ]] || { echo "FATAL: labels must be [A-Za-z0-9_]+" >&2; exit 2; }; done
 WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
 GV="${WS}/stage/gate_v2"
 G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
 PY=/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python
 B=gs://cmu-gpucloud-jjyeung/spatial_v2
-D="${WS}/logs/gate_v2/verdict_${LABEL}/$(date -u +%Y%m%dT%H%M%SZ)"
+D="${WS}/logs/gate_v2/verdict_v2_1_${LABEL}/$(date -u +%Y%m%dT%H%M%SZ)"
 mkdir -p "$(dirname "${D}")"
 mkdir "${D}"  # fails if another invocation made the same directory
+gcs_state() {  # <gcs object> -> prints present | absent | error
+  local err rc=0
+  err="$("${G}" storage ls "$1" 2>&1 >/dev/null)" || rc=$?
+  if [ "${rc}" = 0 ]; then echo present
+  elif printf '%s' "${err}" | grep -q 'matched no objects'; then echo absent
+  else echo error; fi
+}
 fetch_preds() {  # <name> <gcs dir> -> prints ${D}/<name>/x/out/merged_preds.jsonl; fails unless exactly one receipts tar exists
   local n="$1" u="$2" t cnt
   t=$("${G}" storage ls "${u%/}/" 2>/dev/null | grep -E '/eval7_receipts_[^/]*\.tar$' || true)
@@ -29,32 +53,78 @@
   [ -s "${D}/${n}/x/out/merged_preds.jsonl" ] || return 1
   echo "${D}/${n}/x/out/merged_preds.jsonl"
 }
-fetch_small() {  # <gcs object> <local name> -> prints the local path, or nothing if absent
+fetch_small() {  # <gcs object> <local path> -> prints the local path, or nothing if the copy failed
+  mkdir -p "$(dirname "${D}/$2")"
   if "${G}" storage cp "$1" "${D}/$2" >/dev/null 2>&1 && [ -s "${D}/$2" ]; then echo "${D}/$2"; fi
 }
-CP=$(fetch_preds candidate "${CAND_R0}")
+fetch_geom() {  # <name> <label> <subdirs...> -> prints the local dir; exit 3 on a listing or download error
+  local n="$1" l="$2" sub f st; shift 2
+  for sub in "$@"; do
+    st=$(gcs_state "${B}/gate_v2/${l}/${sub}/geom_summary.json")
+    if [ "${st}" = error ]; then echo "LISTING ERROR: ${B}/gate_v2/${l}/${sub}/geom_summary.json (re-run this script)" >&2; return 3; fi
+    [ "${st}" = absent ] && continue
+    [ -n "$(fetch_small "${B}/gate_v2/${l}/${sub}/geom_summary.json" "geom_${n}/geom_summary.json")" ] \
+      || { echo "DOWNLOAD ERROR: ${B}/gate_v2/${l}/${sub}/geom_summary.json (re-run this script)" >&2; return 3; }
+    for f in geom_k1_heldout.json geom_hab90_per_episode.json; do
+      st=$(gcs_state "${B}/gate_v2/${l}/${sub}/${f}")
+      if [ "${st}" = error ]; then echo "LISTING ERROR: ${B}/gate_v2/${l}/${sub}/${f} (re-run this script)" >&2; return 3; fi
+      if [ "${st}" = present ] && [ -z "$(fetch_small "${B}/gate_v2/${l}/${sub}/${f}" "geom_${n}/${f}")" ]; then
+        echo "DOWNLOAD ERROR: ${B}/gate_v2/${l}/${sub}/${f} (re-run this script)" >&2; return 3
+      fi
+      [ "${st}" = absent ] && echo "${f} confirmed absent under gate_v2/${l}/${sub}/" >> "${D}/geom_${n}/ABSENT"
+    done
+    echo "${sub}" > "${D}/geom_${n}/SOURCE"
+    echo "${D}/geom_${n}"; return 0
+  done
+}
 VP=$(fetch_preds v11 "${B}/eval_r0dev_20261201/v11_9d0dbf45")
+BP=$(fetch_preds b0 "${B}/eval_r0dev_20261201/b0_prefill32")
 PP=$(fetch_preds parent "${B}/eval_r0dev_20261201/s2parent_5529a5a3" || true)
-BP=$(fetch_preds b0 "${B}/eval_r0dev_20261201/b0_prefill32" || true)
-CG=$(fetch_small "${B}/gate_v2/${LABEL}/geom/geom_summary.json" cand_geom_summary.json)
-VG=$(fetch_small "${B}/gate_v2/v11_9d0dbf45/geom/geom_summary.json" v11_geom_summary.json)
-PG=$(fetch_small "${B}/gate_v2/s2parent_5529a5a3/geom/geom_summary.json" parent_geom_summary.json)
-CS=$(fetch_small "${B}/gate_v2/${LABEL}/slot/slot_summary.json" cand_slot_summary.json)
+CP=$(fetch_preds candidate "${CAND_R0}" || true)
+CG=$(fetch_geom candidate "${GLABEL}" geom_v2_1 geom)
+VG=$(fetch_geom v11 v11_9d0dbf45 geom_v2_1)
+PG=$(fetch_geom parent s2parent_5529a5a3 geom_v2_1 geom || true)
+CS=$(fetch_small "${B}/gate_v2/${SLABEL}/slot/slot_summary.json" cand_slot_summary.json)
 VS=$(fetch_small "${B}/gate_v2/v11_9d0dbf45/slot/slot_summary.json" v11_slot_summary.json)
 PS=$(fetch_small "${B}/gate_v2/s2parent_5529a5a3/slot/slot_summary.json" parent_slot_summary.json)
 OUT="${D}/verdict.md"
 {
+  echo "# Gate v2.1 verdict: ${LABEL} (geometry label ${GLABEL}, slot label ${SLABEL}; $(TZ=America/New_York date '+%F %T %Z'))"
+  echo
+  for k in geom slot; do
+    R="${WS}/logs/gate_v2/reservations_v2_1/sha_${CSHA:0:16}__${k}"
+    echo "- ${k} attempts recorded for this sha: $( [ -d "${R}" ] && ls "${R}" | tr '\n' ' ' || echo none) (addendum A3.2: one re-run of a missing or INVALID check; a valid FAIL stands)"
+  done
+  for x in candidate v11 parent; do
+    if [ -f "${D}/geom_${x}/SOURCE" ]; then echo "- geometry source ${x}: $(cat "${D}/geom_${x}/SOURCE")/ $( [ -f "${D}/geom_${x}/ABSENT" ] && tr '\n' ';' < "${D}/geom_${x}/ABSENT")"; fi
+  done
+  if [ -f "${D}/geom_candidate/SOURCE" ] && [ "$(cat "${D}/geom_candidate/SOURCE")" != geom_v2_1 ]; then
+    echo "- NOTE: the candidate's geometry comes from a v2 job (no Hab90 per-episode values): T4(iii) is INVALID unless FALLBACK_TOLERANCE_ONLY=1 after one v2.1 re-run (addendum A1.4, A3.2)"
+  fi
+  echo
   if [ -n "${CG}" ] && [ -n "${VG}" ]; then
-    "${PY}" -B -I "${GV}/geom_compare.py" --candidate "${CG}" --v11 "${VG}" ${PG:+--parent "${PG}"} --out "${D}/geom_verdict.json"
+    "${PY}" -B -I "${GV}/geom_compare_v2_1.py" --candidate-dir "${CG}" --v11-dir "${VG}" ${PG:+--parent-dir "${PG}"} \
+      $([ "${FALLBACK_TOLERANCE_ONLY:-0}" = 1 ] && echo --fallback-tolerance-only) --out "${D}/geom_verdict_v2_1.json" \
+      || echo "geom_compare_v2_1.py exited non-zero: T4(iii) stays PENDING (addendum A3.2)"
   else echo "T4(iii): PENDING (geom summaries: candidate ${CG:-missing}, v1.1 ${VG:-missing})"; fi
   echo
   if [ -n "${CS}" ] && [ -n "${VS}" ]; then
-    "${PY}" -B -I "${GV}/slot_compare.py" --candidate "${CS}" --v11 "${VS}" ${PS:+--parent "${PS}"} --out "${D}/slot_verdict.json"
+    "${PY}" -B -I "${GV}/slot_compare.py" --candidate "${CS}" --v11 "${VS}" ${PS:+--parent "${PS}"} --out "${D}/slot_verdict.json" \
+      || echo "slot_compare.py exited non-zero: T4(iv) stays PENDING (addendum A3.2)"
   else echo "T4(iv): PENDING (slot summaries: candidate ${CS:-missing}, v1.1 ${VS:-missing})"; fi
   echo
-  "${PY}" -B -I "${GV}/gate_readout_v2.py" --candidate "${CP}" --candidate-sha "${CSHA}" --candidate-label "${LABEL}" --v11 "${VP}" \
-    ${PP:+--parent "${PP}"} ${BP:+--b0 "${BP}"} \
-    $([ -s "${D}/geom_verdict.json" ] && echo --geom-verdict "${D}/geom_verdict.json") \
-    $([ -s "${D}/slot_verdict.json" ] && echo --slot-verdict "${D}/slot_verdict.json")
+  VERD=()
+  [ -s "${D}/geom_verdict_v2_1.json" ] && VERD+=(--geom-verdict "${D}/geom_verdict_v2_1.json")
+  [ -s "${D}/slot_verdict.json" ] && VERD+=(--slot-verdict "${D}/slot_verdict.json")
+  qa_ok=0
+  if [ -n "${CP}" ]; then
+    "${PY}" -B -I "${GV}/gate_readout_v2_1.py" --candidate "${CP}" --candidate-sha "${CSHA}" --candidate-label "${LABEL}" \
+      --v11 "${VP}" --b0 "${BP}" ${PP:+--parent "${PP}"} "${VERD[@]}" && qa_ok=1 \
+      || echo "gate_readout_v2_1.py stopped on the candidate's predictions (see above)"
+  fi
+  if [ "${qa_ok}" = 0 ]; then
+    "${PY}" -B -I "${GV}/gate_readout_v2_1.py" --no-qa "$([ -n "${CP}" ] && echo 'predictions unreadable or failed their identity check' || echo "no single eval7_receipts tar fetched from ${CAND_R0}")" \
+      --candidate-sha "${CSHA}" --candidate-label "${LABEL}" "${VERD[@]}"
+  fi
 } 2>&1 | tee "${OUT}"
 echo "verdict saved: ${OUT}"
################ diff -u gate_job_body.sh gate_job_body_v2_1.sh
--- gate_job_body.sh	2026-12-01 05:48:17.389581471 -0500
+++ gate_job_body_v2_1.sh	2026-12-01 08:41:58.150664401 -0500
@@ -1,17 +1,15 @@
 # ==============================================================================
-# Body of the L8 gate jobs (lane spatial_v2_v11/geom_slot_gate). submit_gate.sh prepends the #SBATCH lines and
-# a header that sets KIND, LABEL, BUNDLE_URI, BUNDLE_SHA and OUT_URI, then submits the result on Orchard.
-#   KIND=geom   T4(iii): fast_eval --mode native_k1 (K1-heldout) and --mode habitat_e0 (Hab90) on the cold-loaded
-#               bundle, the same two calls eval_g3_gate.py's gate_geometry makes. Outputs geom_k1_heldout.json,
-#               geom_hab90.json, geom_summary.json.
-#   KIND=slot   T4(iv): eval_g3_gate.py --shuffle-on r0 on the fixed 1,000-item R0-dev subset (inputs/slot_subset_v1.jsonl)
-#               with an empty dev_twins file (the script requires one; only R0-dev items are read). Outputs
-#               g3_gate_receipt.json, preds_*.jsonl, slot_summary.json. The script's r0_dev_delta and dev_twins
-#               sub-gates FAIL by construction here (no baseline, no twins), so its exit status 1 is expected.
-#   KIND=setup  CPU-only proof: stages every input of geom and slot, runs imports and input construction without a
-#               model (K1-heldout dataset, Hab90 npz + fast_eval --tiny on CPU, R0-dev subset items + media preflight,
-#               the gate's argument parser, bundle checks, bundle-tokenizer inputs, the gate end to end with a mock
-#               model), and ends with GATE_SETUP_OK.
+# Body of the gate jobs, v2.1 (reports/design_s3_redo_v2_1_gate_addendum.md, amendment A1). submit_gate_v2_1.sh
+# prepends the #SBATCH lines and a header that sets KIND, LABEL, BUNDLE_URI, BUNDLE_SHA and OUT_URI.
+# Identical to gate_job_body.sh except in KIND=geom:
+#   - the Hab90 pass runs through a recording wrapper (fast_eval_perunit.py, written below) that calls fast_eval's own
+#     main() with the same arguments and saves the per-episode depth rows fast_eval computes but does not write
+#     (geom_hab90_per_episode.json). The evaluation code is not changed. The wrapper checks that the recorded rows
+#     reproduce the receipt's raw and fovfix means exactly (nanmean, 5 decimals) and exits 1 otherwise.
+#   - K1-heldout is unchanged (fast_eval already saves per_clip in geom_k1_heldout.json).
+#   - geom_summary.json gains k1_per_clip_n, hab90_per_episode_n and hab90_per_episode_reproduced; outputs go to
+#     OUT_URI (.../<label>/geom_v2_1/), never over the v2 outputs in .../<label>/geom/.
+# KIND=slot is unchanged from gate_job_body.sh (outputs .../<label>/slot/). KIND=setup is not carried over (use gate_job_body.sh).
 # Writes only under node-local /tmp/gate_<job> (job-private; nothing is deleted) and to OUT_URI on GCS.
 # ==============================================================================
 set -euo pipefail
@@ -25,7 +23,7 @@
 INPUTS="${GCSR}/gate_v2/inputs"
 PY="/project/community/jjyeung/45e92888780e/envs/e_sv/bin/python"
 W="/tmp/gate_${SLURM_JOB_ID}"
-mkdir -p "${W}/stage" "${W}/code" "${W}/out" "${W}/cache/tmp" "${W}/cache/xdg" "${W}/cache/hf/hub" "${W}/cache/torch" \
+mkdir -p "${W}/stage" "${W}/code" "${W}/out" "${W}/wrap" "${W}/cache/tmp" "${W}/cache/xdg" "${W}/cache/hf/hub" "${W}/cache/torch" \
   "${W}/cache/triton" "${W}/cache/pip" "${W}/xdg_config" "${W}/mplconfig"
 LOG="${W}/job.log"
 exec > >(tee -a "${LOG}") 2>&1
@@ -43,7 +41,7 @@
 trap 'rc=$?; echo "EXIT rc=${rc} kind=${KIND} label=${LABEL} at $(date -u +%FT%TZ)"; kill "${MIRROR_PID}" 2>/dev/null || true; sleep 2; upload_log' EXIT
 T0=$(date +%s)
 el() { echo "$(( $(date +%s) - T0 ))s"; }
-echo "host=$(hostname) job=${SLURM_JOB_ID} kind=${KIND} label=${LABEL} start=$(date -u +%FT%TZ) gpus=${CUDA_VISIBLE_DEVICES:-none} nvidia_smi=$( (nvidia-smi -L 2>/dev/null || true) | wc -l)"
+echo "host=$(hostname) job=${SLURM_JOB_ID} kind=${KIND} label=${LABEL} body=gate_job_body_v2_1 start=$(date -u +%FT%TZ) gpus=${CUDA_VISIBLE_DEVICES:-none} nvidia_smi=$( (nvidia-smi -L 2>/dev/null || true) | wc -l)"
 echo "bundle=${BUNDLE_URI:-none} sha=${BUNDLE_SHA:-none} out=${OUT_URI}"
 df -h /tmp | tail -1
 
@@ -83,9 +81,88 @@
 from spatial_v2.train_stage2 import cold_load_consolidated_bundle
 from spatial_v2.stage2_model import SpatialV2Stage2Model
 assert hasattr(SpatialV2Stage2Model, "generate_zero_tool")
+assert callable(spatial_v2.fast_eval._compute_depth_metrics_np)
 print(f"[preflight] imports OK torch={torch.__version__} transformers={transformers.__version__} cuda={torch.cuda.is_available()}")
 '
 
+# --- v2.1 recording wrapper for the Hab90 pass (written here so the job script stays one file) ---
+cat > "${W}/wrap/fast_eval_perunit.py" <<'PYWRAP'
+"""Gate v2.1 wrapper: run spatial_v2.fast_eval's own main() unchanged and save the per-episode Habitat depth rows.
+
+Usage: python -B fast_eval_perunit.py <per_episode_out.json> <fast_eval arguments ...>   (--mode habitat_e0 only)
+eval_habitat_e0_fov computes one _compute_depth_metrics_np row per episode for `raw` and then for `fovfix`, and saves
+only their nanmean rounded to 5 decimals. This wrapper records every call while main() runs, then requires that
+(a) there are exactly 2 x num_episodes calls, alternating raw, fovfix in episode order, and (b) the nanmean of the
+recorded rows, rounded to 5 decimals as fast_eval rounds it, equals every reported raw and fovfix metric. Exit 1 otherwise.
+"""
+import json
+import sys
+
+import numpy as np
+
+import spatial_v2.fast_eval as FE
+
+KEYS = ("absrel", "si_absrel", "delta1", "delta2", "median_scale_ratio")
+
+
+def main():
+    out_path, args = sys.argv[1], sys.argv[2:]
+    rec = []
+    orig = FE._compute_depth_metrics_np
+
+    def recording(pred, gt, valid):
+        r = orig(pred, gt, valid)
+        rec.append(dict(r))
+        return r
+
+    FE._compute_depth_metrics_np = recording
+    sys.argv = ["spatial_v2.fast_eval"] + args
+    try:
+        FE.main()
+    finally:
+        FE._compute_depth_metrics_np = orig
+    a = FE.parse_args()
+    if a.mode != "habitat_e0":
+        raise SystemExit("fast_eval_perunit.py is for --mode habitat_e0 only")
+    hab = json.loads(open(a.out_json).read())["habitat_e0"]
+    npz = np.load(str(a.habitat_npz), allow_pickle=True)
+    n_frames = len(npz["rgb"])
+    ep_ids = npz["episode_ids"] if "episode_ids" in npz.files else (np.arange(n_frames) // 5)
+    ep_to_idx = {}
+    for i, ep in enumerate(ep_ids.tolist()):  # the grouping eval_habitat_e0_fov applies
+        ep_to_idx.setdefault(int(ep), []).append(i)
+    episodes = sorted(ep_to_idx.items())
+    if a.max_episodes is not None:
+        episodes = episodes[: a.max_episodes]
+    problems = []
+    if len(rec) != 2 * len(episodes) or hab.get("num_episodes") != len(episodes):
+        problems.append(f"recorded {len(rec)} rows for {len(episodes)} episodes (receipt num_episodes {hab.get('num_episodes')})")
+    raw_rows, fov_rows = rec[0::2], rec[1::2]
+    check = {}
+    if not problems:
+        for name, rows in (("raw", raw_rows), ("fovfix", fov_rows)):
+            for k in KEYS:
+                got = round(float(np.nanmean([r[k] for r in rows])), 5)
+                check[f"{name}.{k}"] = [got, hab[name][k]]
+                if got != hab[name][k]:
+                    problems.append(f"{name}.{k}: recorded mean {got} != receipt {hab[name][k]}")
+    out = {"kind": "gate_v2_1_hab90_per_episode", "unit": "episode", "num_episodes": len(episodes),
+           "num_frames": sum(len(ix) for _, ix in episodes), "receipt_reproduced": not problems, "problems": problems,
+           "check": check,
+           "episodes": [{"episode_id": int(e), "frame_indices": [int(i) for i in ix], "raw": raw_rows[j] if j < len(raw_rows) else None,
+                         "fovfix": fov_rows[j] if j < len(fov_rows) else None} for j, (e, ix) in enumerate(episodes)]}
+    with open(out_path, "w") as f:
+        f.write(json.dumps(out, indent=2) + "\n")
+    print(f"[perunit] episodes {len(episodes)} rows {len(rec)} receipt_reproduced {not problems} {problems}", flush=True)
+    if problems:
+        raise SystemExit(1)
+
+
+if __name__ == "__main__":
+    main()
+PYWRAP
+sha256sum "${W}/wrap/fast_eval_perunit.py"
+
 stage_bundle() {
   BUNDLE_DIR="${W}/bundle"; mkdir -p "${BUNDLE_DIR}"
   gcloud storage cp -r "${BUNDLE_URI%/}/*" "${BUNDLE_DIR}/" >/dev/null
@@ -124,21 +201,26 @@
   stage_k1
   stage_bundle
   nvidia-smi --query-gpu=name,memory.total,memory.used --format=csv,noheader
-  for spec in "native_k1:k1_heldout" "habitat_e0:hab90"; do
-    mode="${spec%%:*}"; name="${spec##*:}"
-    echo "[geom] fast_eval --mode ${mode} start ($(el))"
-    "${PY}" -B -m spatial_v2.fast_eval --mode "${mode}" --bundle-dir "${BUNDLE_DIR}" --out-json "${W}/out/geom_${name}.json" \
-      "${GEOM_PATH_ARGS[@]}" > "${W}/out/fast_eval_${name}.stdout" 2> "${W}/out/fast_eval_${name}.stderr" \
-      || { echo "FATAL: fast_eval ${mode} failed"; tail -n 60 "${W}/out/fast_eval_${name}.stderr"; exit 1; }
-    tail -n 5 "${W}/out/fast_eval_${name}.stderr" || true
-    echo "[geom] fast_eval --mode ${mode} done ($(el))"
-  done
+  echo "[geom] fast_eval --mode native_k1 start ($(el))"
+  "${PY}" -B -m spatial_v2.fast_eval --mode native_k1 --bundle-dir "${BUNDLE_DIR}" --out-json "${W}/out/geom_k1_heldout.json" \
+    "${GEOM_PATH_ARGS[@]}" > "${W}/out/fast_eval_k1_heldout.stdout" 2> "${W}/out/fast_eval_k1_heldout.stderr" \
+    || { echo "FATAL: fast_eval native_k1 failed"; tail -n 60 "${W}/out/fast_eval_k1_heldout.stderr"; exit 1; }
+  tail -n 5 "${W}/out/fast_eval_k1_heldout.stderr" || true
+  echo "[geom] fast_eval --mode native_k1 done ($(el))"
+  echo "[geom] fast_eval --mode habitat_e0 (recording wrapper) start ($(el))"
+  "${PY}" -B "${W}/wrap/fast_eval_perunit.py" "${W}/out/geom_hab90_per_episode.json" --mode habitat_e0 --bundle-dir "${BUNDLE_DIR}" \
+    --out-json "${W}/out/geom_hab90.json" "${GEOM_PATH_ARGS[@]}" > "${W}/out/fast_eval_hab90.stdout" 2> "${W}/out/fast_eval_hab90.stderr" \
+    || { echo "FATAL: fast_eval habitat_e0 (recording wrapper) failed"; tail -n 60 "${W}/out/fast_eval_hab90.stderr"; tail -n 5 "${W}/out/fast_eval_hab90.stdout"; exit 1; }
+  tail -n 5 "${W}/out/fast_eval_hab90.stderr" || true
+  grep '^\[perunit\]' "${W}/out/fast_eval_hab90.stdout" || true
+  echo "[geom] fast_eval --mode habitat_e0 done ($(el))"
   "${PY}" -B - "${W}/out" "${BUNDLE_SHA}" "${LABEL}" "${SLURM_JOB_ID}" <<'PY'
 import json, sys
 from pathlib import Path
 out, sha, label, job = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
 k1 = json.loads((out / "geom_k1_heldout.json").read_text())["native_k1_heldout"]
 hab = json.loads((out / "geom_hab90.json").read_text())["habitat_e0"]
+pe = json.loads((out / "geom_hab90_per_episode.json").read_text())
 cur = {  # the same keys and sources as eval_g3_gate.gate_geometry's `cur`
     "k1_rot_med_deg": k1.get("overall", {}).get("rot_med_deg"),
     "k1_absrel": k1.get("overall", {}).get("absrel"),
@@ -147,21 +229,24 @@
     "hab90_fovfix_delta1": hab.get("fovfix", {}).get("delta1"),
     "latency_p95_ms": k1.get("latency_batch1_ms", {}).get("p95"),
 }
-summ = {"kind": "gate_v2_geom_summary", "label": label, "job": job, "bundle_sha256": sha, "current": cur,
+summ = {"kind": "gate_v2_geom_summary", "body": "gate_job_body_v2_1", "label": label, "job": job, "bundle_sha256": sha, "current": cur,
         "k1_num_clips": k1.get("num_clips"), "k1_heads_trained": k1.get("heads_trained"),
         "k1_trained_subsystems": k1.get("trained_subsystems"), "k1_elapsed_sec": k1.get("elapsed_sec"),
         "k1_overall": k1.get("overall"), "hab90_num_episodes": hab.get("num_episodes"), "hab90_num_frames": hab.get("num_frames"),
         "hab90_heads_trained": hab.get("heads_trained"), "hab90_raw": hab.get("raw"), "hab90_fovfix": hab.get("fovfix"),
-        "hab90_latency_batch1_ms": hab.get("latency_batch1_ms"), "k1_peak_vram_gib": k1.get("peak_vram_gib")}
+        "hab90_latency_batch1_ms": hab.get("latency_batch1_ms"), "k1_peak_vram_gib": k1.get("peak_vram_gib"),
+        "k1_per_clip_n": len(k1.get("per_clip") or []), "hab90_per_episode_n": len(pe.get("episodes") or []),
+        "hab90_per_episode_reproduced": pe.get("receipt_reproduced")}
 (out / "geom_summary.json").write_text(json.dumps(summ, indent=2) + "\n")
 print(json.dumps(summ, indent=2))
 assert k1.get("num_clips") and hab.get("num_frames"), "empty geometry evaluation"
+assert summ["k1_per_clip_n"] == k1.get("num_clips") and summ["hab90_per_episode_n"] == hab.get("num_episodes") and pe.get("receipt_reproduced") is True, "per-unit values incomplete"
 PY
-  for f in geom_k1_heldout.json geom_hab90.json geom_summary.json fast_eval_k1_heldout.stderr fast_eval_hab90.stderr; do
+  for f in geom_k1_heldout.json geom_hab90.json geom_hab90_per_episode.json geom_summary.json fast_eval_k1_heldout.stderr fast_eval_hab90.stderr; do
     gcloud storage cp "${W}/out/${f}" "${OUT_URI%/}/${f}" >/dev/null
   done
   gcloud storage ls "${OUT_URI%/}/geom_summary.json" >/dev/null
-  echo "GEOM_DONE label=${LABEL} ($(el))"
+  echo "GEOM_DONE label=${LABEL} body=v2_1 ($(el))"
   ;;
 slot)
   stage_r0
@@ -194,89 +279,5 @@
   gcloud storage ls "${OUT_URI%/}/slot_summary.json" >/dev/null
   echo "SLOT_DONE label=${LABEL} ($(el))"
   ;;
-setup)
-  export CUDA_VISIBLE_DEVICES=""
-  stage_verified "${HAB_NPZ}" "${W}/stage"
-  stage_k1
-  stage_r0
-  # 1. Geometry inputs: the K1-heldout split exactly as fast_eval builds it, every clip loaded and collated; Hab90 npz
-  #    read as fast_eval reads it; fast_eval's own CLI (--mode habitat_e0 --tiny) end to end on CPU with the real npz.
-  "${PY}" -B - "${K1}" "${W}/stage/$(basename "${HAB_NPZ}")" <<'PY'
-import sys, time, numpy as np
-from torch.utils.data import DataLoader
-from spatial_v2.data_k1_local import LocalK1CaptureDataset, collate_k1_batch
-k1, hab = sys.argv[1], sys.argv[2]
-t0 = time.time()
-ds = LocalK1CaptureDataset(split="val", num_views=16, grid_h=20, grid_w=20, manifest_path=f"{k1}/manifest_train_clean.json",
-                           frames_root=f"{k1}/frames", excl_dir=f"{k1}/exclusions", gt_root=f"{k1}/gt", random_subsample=False)
-print("K1-heldout (split=val) captures:", len(ds), "rooms:", len({r.room for r in ds.records}), "summary keys:", sorted(ds.split_summary)[:12])
-n = 0
-for b in DataLoader(ds, batch_size=1, shuffle=False, num_workers=2, collate_fn=collate_k1_batch):
-    n += 1
-    if n == 1:
-        print("batch keys:", sorted(b)[:20], "rgb_da3", tuple(b["rgb_da3"].shape), "depth_gt", tuple(b["depth_gt"].shape))
-print(f"K1-heldout clips loaded: {n} in {time.time() - t0:.0f}s")
-z = np.load(hab, allow_pickle=True)
-ep = z["episode_ids"] if "episode_ids" in z.files else np.arange(len(z["rgb"])) // 5
-print("Hab90 npz:", {k: tuple(z[k].shape) for k in z.files}, "episodes:", len(set(ep.tolist())))
-assert n == len(ds) and n > 0
-PY
-  "${PY}" -B -m spatial_v2.fast_eval --mode habitat_e0 --tiny --out-json "${W}/out/setup_hab90_tiny.json" "${GEOM_PATH_ARGS[@]}" > "${W}/out/setup_hab90_tiny.stdout"
-  "${PY}" -B -c 'import json,sys; h=json.load(open(sys.argv[1]))["habitat_e0"]; print("fast_eval --tiny habitat_e0 on CPU:", h["num_episodes"], "episodes", h["num_frames"], "frames, fovfix", h["fovfix"], "weights", h["weights_source"])' "${W}/out/setup_hab90_tiny.json"
-  echo "[setup] geometry inputs OK ($(el))"
-  # 2. Slot inputs: the gate's own loaders and media preflight on the 1,000-item subset.
-  "${PY}" -B - "${SUBSET}" "${TWINS_EMPTY}" "${MEDIA_DIR}" <<'PY'
-import sys, collections
-from spatial_v2 import eval_7bench_qa as E
-r0 = E.load_items(sys.argv[1], benchmark="r0_dev"); tw = E.load_items(sys.argv[2], benchmark="dev_twins")
-print("subset items:", len(r0), dict(sorted(collections.Counter(i.category for i in r0).items())), "dev_twins items:", len(tw))
-print("preflight_media:", E.preflight_media(r0 + tw, sys.argv[3]))
-assert len(r0) == 1000 and not tw
-PY
-  # 3. Bundle checks (Stage-2 parent: the bundle without manifest.json) and bundle-tokenizer inputs for 24 subset items.
-  stage_bundle
-  "${PY}" -B - "${BUNDLE_DIR}" "${BUNDLE_SHA}" "${SUBSET}" "${MEDIA_DIR}" <<'PY'
-import sys, time
-from spatial_v2 import eval_7bench_qa as E
-from spatial_v2.stage3_data import build_zero_tool_eval_inputs
-bdir, sha, sub, media = sys.argv[1:5]
-t0 = time.time()
-info = E.verify_sealed_bundle(bdir, sha, 72)
-print("verify_sealed_bundle:", {k: info[k] for k in ("bundle_sha256", "num_tensors", "gated_deltanet_fp32", "stage")}, f"{time.time()-t0:.0f}s")
-tok = E.load_eval_tokenizer(bdir)
-items = E.load_items(sub, benchmark="r0_dev")
-for it in items[:24]:
-    kw = build_zero_tool_eval_inputs(dict(it.model_input), tokenizer=tok, model=None, device="cpu", media_root=media, num_views=16)
-print("bundle-tokenizer inputs built for 24 items; rgb_qwen", tuple(kw["rgb_qwen"].shape), "input_ids", tuple(kw["input_ids"].shape))
-PY
-  # 4. The slot gate end to end with a mock model (same argument list as KIND=slot plus --mock-model; no weights loaded).
-  mkdir -p "${W}/mock"
-  cat > "${W}/mock/gate_v2_mock.py" <<'MOCK'
-"""Mock generate_zero_tool model for the CPU setup proof: a fixed, item-independent answer (never reads gold)."""
-class _M:
-    is_mock = True
-    training = False
-    def generate_zero_tool(self, prompt_text, model_input, max_new_tokens=32, temperature=0.0, slot_intervention_mode="none", **_):
-        text = "<answer>A</answer>" if model_input.get("options") else "<answer>2</answer>"
-        return {"generated_ids": None, "texts": [text], "prefill_ms": 1.0, "decode_ms": 1.0}
-def make(bundle_dir=None):
-    return _M()
-MOCK
-  slot_gate_args "${W}/out/mock_gate"
-  MOCK_ARGS=(); skip=0
-  for a in "${SLOT_ARGS[@]}"; do  # the mock adapter has no tokenizer: drop --input-builder (default text builder)
-    if [ "${skip}" = 1 ]; then skip=0; continue; fi
-    if [ "${a}" = "--input-builder" ]; then skip=1; continue; fi
-    MOCK_ARGS+=("${a}")
-  done
-  set +e
-  "${PY}" -B -m spatial_v2.eval_g3_gate "${MOCK_ARGS[@]}" --mock-model gate_v2_mock:make
-  rc=$?
-  set -e
-  echo "[setup] mock eval_g3_gate exit ${rc} (1 expected)"
-  "${PY}" -B -c 'import json,sys; r=json.load(open(sys.argv[1])); s=r["gates"]["slot_shuffle_drop"]; print("mock receipt: model_source", r["model_source"], "slot n", s["n"], "drop_pp", s["drop_pp"], "verdicts", {k: v["verdict"] for k, v in r["gates"].items()}); assert s["n"] == 1000 and r["model_source"] == "mock"' "${W}/out/mock_gate/g3_gate_receipt.json"
-  gcloud storage cp "${W}/out/mock_gate/g3_gate_receipt.json" "${OUT_URI%/}/mock_g3_gate_receipt.json" >/dev/null
-  echo "GATE_SETUP_OK job=${SLURM_JOB_ID} k1_heldout_and_hab90_inputs=ok slot_subset=1000 bundle_checks=ok mock_gate=ok elapsed=$(el)"
-  ;;
-*) echo "FATAL: unknown KIND=${KIND}" >&2; exit 2 ;;
+*) echo "FATAL: KIND=${KIND} is not geom or slot in gate_job_body_v2_1 (setup: use gate_job_body.sh)" >&2; exit 2 ;;
 esac
################ diff -u submit_gate.sh submit_gate_v2_1.sh
--- submit_gate.sh	2026-12-01 07:05:31.772521823 -0500
+++ submit_gate_v2_1.sh	2026-12-01 10:50:27.694116561 -0500
@@ -1,15 +1,23 @@
 #!/usr/bin/env bash
-# Submit one L8 gate job on Orchard (run on Trinity; ships the job script over one plain `ssh orchard 'bash -s'`).
-#   bash submit_gate.sh <setup|geom|slot> <label> <bundle_gcs_uri> <bundle_weights_sha256> [preempt|general]
-#   DRY=1 bash submit_gate.sh ...   -> prints "DRY RUN (not submitted):", the job script and `sbatch --test-only`; submits nothing.
-# label: a short checkpoint name, e.g. v11_9d0dbf45, s2parent_5529a5a3, v12_<sha8>. Outputs go to
-#   gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/<label>/<geom|slot>/   (setup: .../gate_v2/setup_check/)
-# Partition: preempt (default; qos preempt_qos) or general (qos general_qos). Never advanced.
-# The composed job script and remote payload are kept under logs/gate_v2/jobscripts/. Nothing is deleted.
+# Submit one gate job on Orchard with the v2.1 job body (run on Trinity; one plain `ssh orchard 'bash -s'`).
+#   bash submit_gate_v2_1.sh <geom|slot> <label> <bundle_gcs_uri> <bundle_weights_sha256> [preempt|general]
+#   DRY=1 bash submit_gate_v2_1.sh ...  -> prints "DRY RUN (not submitted):", the job script and `sbatch --test-only`; submits nothing.
+# Differences from submit_gate.sh (reports/design_s3_redo_v2_1_gate_addendum.md, A1):
+#   - body gate_job_body_v2_1.sh (geom saves per-episode Hab90 rows); job names start a15_gv21_.
+#   - geom writes gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/<label>/geom_v2_1/ with --time=00:30:00 (v2 geom took <= 9 min 08 s);
+#     slot writes .../<label>/slot/ with --time=01:30:00 as before.
+#   - refuses to submit (and to dry-run) when the output prefix already holds any object, or when that cannot be confirmed,
+#     so no GCS output is ever replaced; a real submission first reserves <label>/<kind> by creating
+#     logs/gate_v2/reservations_v2_1/<label>__<kind> (mkdir is atomic) and refuses if it exists. Submit every v2.1 gate job
+#     from this workspace on trinity-2-18. A re-run uses a new label (e.g. <label>_r2; addendum A3.2); each weights sha may
+#     have at most two attempts per kind (logs/gate_v2/reservations_v2_1/sha_<sha16>__<kind>/<label>/), and only a missing
+#     or INVALID first attempt justifies the second.
+# Partition: preempt (default; qos preempt_qos) or general (qos general_qos). Never advanced. Nothing is deleted.
 set -euo pipefail
 KIND="${1:?kind}"; LABEL="${2:?label}"; BUNDLE_URI="${3:?bundle uri}"; BUNDLE_SHA="${4:?bundle sha256}"; PART="${5:-preempt}"
 WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
-BODY="${WS}/stage/gate_v2/gate_job_body.sh"
+BODY="${WS}/stage/gate_v2/gate_job_body_v2_1.sh"
+G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
 [[ "${BUNDLE_SHA}" =~ ^[0-9a-f]{64}$ ]] || { echo "FATAL: bundle sha256 must be 64 hex" >&2; exit 2; }
 [[ "${LABEL}" =~ ^[A-Za-z0-9_]+$ ]] || { echo "FATAL: label must be [A-Za-z0-9_]+" >&2; exit 2; }
 case "${PART}" in
@@ -19,13 +27,31 @@
 esac
 OUTB="gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2"
 case "${KIND}" in
-  setup) RES=("-c 8" "--mem=64G" "--time=00:30:00"); OUT_URI="${OUTB}/setup_check" ;;
-  geom|slot) RES=("--gpus-per-node=1" "-c 16" "--mem=256G" "--time=01:30:00"); OUT_URI="${OUTB}/${LABEL}/${KIND}" ;;
-  *) echo "FATAL: kind must be setup, geom or slot" >&2; exit 2 ;;
+  geom) RES=("--gpus-per-node=1" "-c 16" "--mem=256G" "--time=00:30:00"); OUT_URI="${OUTB}/${LABEL}/geom_v2_1"; SUMMARY=geom_summary.json ;;
+  slot) RES=("--gpus-per-node=1" "-c 16" "--mem=256G" "--time=01:30:00"); OUT_URI="${OUTB}/${LABEL}/slot"; SUMMARY=slot_summary.json ;;
+  *) echo "FATAL: kind must be geom or slot" >&2; exit 2 ;;
 esac
-JNAME="a15_gv2_${KIND}_${LABEL:0:12}"
+ls_rc=0; ls_err="$("${G}" storage ls "${OUT_URI}/**" 2>&1 >/dev/null)" || ls_rc=$?  # set -e must not stop here
+if [ "${ls_rc}" = 0 ]; then
+  echo "FATAL: ${OUT_URI}/ already holds objects (expected ${SUMMARY} and job logs); use a new label so no output is replaced" >&2; exit 2
+elif ! printf '%s' "${ls_err}" | grep -q 'matched no objects'; then
+  echo "FATAL: cannot confirm that ${OUT_URI}/ is empty (gcloud storage ls rc=${ls_rc}); not submitting" >&2; exit 2
+fi
+RESV="${WS}/logs/gate_v2/reservations_v2_1/${LABEL}__${KIND}"
+SHAR="${WS}/logs/gate_v2/reservations_v2_1/sha_${BUNDLE_SHA:0:16}__${KIND}"   # attempts for these weights (addendum A3.2)
+[ -e "${RESV}" ] && { echo "FATAL: ${LABEL}/${KIND} is already reserved (${RESV}); use a new label" >&2; exit 2; }
+NATT=$(ls "${SHAR}" 2>/dev/null | wc -l)
+[ "${NATT}" -ge 2 ] && { echo "FATAL: ${KIND} already has ${NATT} attempts for sha ${BUNDLE_SHA:0:16} ($(ls "${SHAR}" | tr '\n' ' ')); A3.2 allows one re-run" >&2; exit 2; }
+if [ "${DRY:-0}" != "1" ]; then
+  mkdir -p "$(dirname "${RESV}")" "${SHAR}"
+  mkdir "${RESV}" 2>/dev/null || { echo "FATAL: ${LABEL}/${KIND} is already reserved (${RESV}); use a new label" >&2; exit 2; }
+  mkdir "${SHAR}/${LABEL}" 2>/dev/null || { echo "FATAL: ${LABEL} is already an attempt for sha ${BUNDLE_SHA:0:16}" >&2; exit 2; }
+  echo "$(TZ=America/New_York date '+%F %T %Z') reserved by submit_gate_v2_1.sh pid $$ host $(hostname -s)" > "${RESV}/RESERVED"
+  echo "$(TZ=America/New_York date '+%F %T %Z') attempt ${LABEL} (${KIND}) for sha ${BUNDLE_SHA}" > "${SHAR}/${LABEL}/ATTEMPT"
+fi
+JNAME="a15_gv21_${KIND}_${LABEL:0:12}"
 TS="$(date -u +%Y%m%dT%H%M%SZ)"
-JD="${WS}/logs/gate_v2/jobscripts"; mkdir -p "${JD}"
+JD="${WS}/logs/gate_v2/jobscripts_v2_1"; mkdir -p "${JD}"
 JOB="${JD}/${KIND}_${LABEL}_${TS}.sh"
 {
   echo '#!/usr/bin/env bash'
@@ -62,8 +88,8 @@
   {
     echo 'echo "== submit"'
     echo "sbatch --parsable <<'JOB_EOF'"; cat "${JOB}"; echo 'JOB_EOF'
-    echo 'echo "== squeue"; squeue -u jjyeung -h -o "%i %j %P %T %M %R" | grep a15_gv2 || true'
+    echo 'echo "== squeue"; squeue -u jjyeung -h -o "%i %j %P %T %M %R" | grep a15_gv21 || true'
   } > "${PAY}"
 fi
-echo "[submit_gate] job script ${JOB}" >&2
+echo "[submit_gate_v2_1] job script ${JOB}" >&2
 timeout 180 ssh orchard 'bash -s' < "${PAY}"
################ diff -u dryrun_check.sh dryrun_check_v2_1.sh
--- dryrun_check.sh	2026-12-01 07:28:42.409967840 -0500
+++ dryrun_check_v2_1.sh	2026-12-01 08:42:26.087573901 -0500
@@ -1,31 +1,33 @@
 #!/usr/bin/env bash
-# Self-checking dry run of submit_gate.sh (same arguments). PASS only if the first non-warning output line of the
-# dry run is exactly "DRY RUN (not submitted):" and `squeue -u jjyeung` shows no new a15_gv2 job afterwards.
-#   bash dryrun_check.sh <setup|geom|slot> <label> <bundle_uri> <sha256> [preempt|general]
+# Self-checking dry run of submit_gate_v2_1.sh (same arguments). PASS only if (1) the first non-warning output line of the
+# dry run is exactly "DRY RUN (not submitted):", (2) `squeue -u jjyeung` after the dry run shows no job id that was not
+# there before it (any job name, not only ours), (3) sbatch --test-only and both squeue calls returned 0.
+#   bash dryrun_check_v2_1.sh <geom|slot> <label> <bundle_uri> <sha256> [preempt|general]
+# Differs from dryrun_check.sh only in the wrapper it calls and in counting every new job, as the v2.1 brief requires.
 set -uo pipefail
 WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
-D="${WS}/logs/gate_v2/dryruns"; mkdir -p "${D}"
+D="${WS}/logs/gate_v2/dryruns_v2_1"; mkdir -p "${D}"
 TS="$(date -u +%Y%m%dT%H%M%SZ)"
 OUT="${D}/dry_${1}_${2}_${TS}.out"
 before=$(timeout 60 ssh orchard 'squeue -u jjyeung -h -o "%i %j"; echo "SQUEUE_RC=$?"' 2>/dev/null)
 before_ok=$(printf '%s\n' "${before}" | grep -c '^SQUEUE_RC=0$' || true)
-before=$(printf '%s\n' "${before}" | grep -v '^SQUEUE_RC=' | sort)
-DRY=1 bash "${WS}/stage/gate_v2/submit_gate.sh" "$@" > "${OUT}" 2>&1
+before=$(printf '%s\n' "${before}" | grep -v '^SQUEUE_RC=' | awk '{print $1}' | sort)
+DRY=1 bash "${WS}/stage/gate_v2/submit_gate_v2_1.sh" "$@" > "${OUT}" 2>&1
+wrc=$?
 # Warnings skipped: the submit wrapper's own path line and the IAP tunnel's multi-line NumPy warning on stderr.
-first=$(grep -v -E '^(\[submit_gate\]|[Ww]arning|WARNING|\*\*|To increase the performance of the tunnel|please see https://cloud\.google\.com/iap)' "${OUT}" | grep -v '^[[:space:]]*$' | head -n 1)
-after=$(sed -n '/^== squeue after$/,$p' "${OUT}" | tail -n +2 | grep -v '^SQUEUE_RC=' | awk '{print $1" "$2}' | sort)
+first=$(grep -v -E '^(\[submit_gate_v2_1\]|[Ww]arning|WARNING|\*\*|To increase the performance of the tunnel|please see https://cloud\.google\.com/iap)' "${OUT}" | grep -v '^[[:space:]]*$' | head -n 1)
+after=$(sed -n '/^== squeue after$/,$p' "${OUT}" | tail -n +2 | grep -v '^SQUEUE_RC=' | awk '{print $1}' | sort)
 rcs_ok=0
 [ "$(grep -c '^TEST_ONLY_RC=' "${OUT}" || true)" = 1 ] && grep -q '^TEST_ONLY_RC=0$' "${OUT}" && rcs_ok=$((rcs_ok + 1))
 [ "$(grep -c '^SQUEUE_RC=' "${OUT}" || true)" = 1 ] && grep -q '^SQUEUE_RC=0$' "${OUT}" && rcs_ok=$((rcs_ok + 1))
-new_mine=$(comm -13 <(printf '%s\n' "${before}") <(printf '%s\n' "${after}") | grep a15_gv2 || true)
-new_other=$(comm -13 <(printf '%s\n' "${before}") <(printf '%s\n' "${after}") | grep -v a15_gv2 || true)
+new_jobs=$(comm -13 <(printf '%s\n' "${before}") <(printf '%s\n' "${after}") | grep -v '^$' || true)
 testonly=$(grep -E '^sbatch: ' "${OUT}" | head -n 2)
-echo "dry-run output: ${OUT}"
+echo "dry-run output: ${OUT} (wrapper exit ${wrc})"
 echo "first non-warning line: ${first}"
 echo "sbatch --test-only: ${testonly:-<none>}"
-echo "new a15_gv2 jobs after dry run: ${new_mine:-none}; other new jobs (not ours): ${new_other:-none}"
+echo "squeue -u jjyeung: jobs before $(printf '%s\n' "${before}" | grep -c . || true), after $(printf '%s\n' "${after}" | grep -c . || true); new job ids: ${new_jobs:-none}"
 echo "status lines: squeue before ok=${before_ok}; TEST_ONLY_RC=0 and SQUEUE_RC=0 found=${rcs_ok}/2"
-if [ "${first}" = "DRY RUN (not submitted):" ] && [ -z "${new_mine}" ] && [ "${before_ok}" = 1 ] && [ "${rcs_ok}" = 2 ]; then
+if [ "${wrc}" = 0 ] && [ "${first}" = "DRY RUN (not submitted):" ] && [ -z "${new_jobs}" ] && [ "${before_ok}" = 1 ] && [ "${rcs_ok}" = 2 ]; then
   echo "DRYRUN_CHECK_PASS"
 else
   echo "DRYRUN_CHECK_FAIL"; exit 1
################ diff -u run_gate_jobs.sh run_gate_jobs_v2_1.sh
--- run_gate_jobs.sh	2026-12-01 06:00:32.217079396 -0500
+++ run_gate_jobs_v2_1.sh	2026-12-01 08:43:32.770360400 -0500
@@ -1,28 +1,30 @@
 #!/usr/bin/env bash
-# Submit the T4(iii) geometry and T4(iv) slot jobs for one bundle, each after a passing self-checking dry run, and put
-# them under the detached watchdog. Run on Trinity.
-#   bash run_gate_jobs.sh <label> <bundle_gcs_uri> <weights_sha256> [preempt|general] [geom|slot|both]
-# Outputs: gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/<label>/{geom,slot}/; status: logs/gate_v2/watch_<jobid>_status.txt
+# Submit the v2.1 geometry job (T4(iii), per-unit values saved) and the slot job (T4(iv), unchanged) for one bundle, each
+# after a passing self-checking dry run, and put them under the v2.1 watchdog. Run on Trinity.
+#   bash run_gate_jobs_v2_1.sh <label> <bundle_gcs_uri> <weights_sha256> [preempt|general] [geom|slot|both]
+# Outputs: gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/<label>/{geom_v2_1,slot}/; status: logs/gate_v2/watch_<jobid>_status.txt
+# Stops at the first failed dry run or unparsed job id (no retry loop). Never advanced.
 set -euo pipefail
 LABEL="${1:?label}"; URI="${2:?bundle uri}"; SHA="${3:?sha256}"; PART="${4:-preempt}"; WHICH="${5:-both}"
 WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
 GV="${WS}/stage/gate_v2"; L="${WS}/logs/gate_v2"
 kinds=(geom slot); [ "${WHICH}" = both ] || kinds=("${WHICH}")
 for k in "${kinds[@]}"; do
-  bash "${GV}/dryrun_check.sh" "${k}" "${LABEL}" "${URI}" "${SHA}" "${PART}" | tee -a "${L}/dryrun_checks.log" | grep -q '^DRYRUN_CHECK_PASS$' \
-    || { echo "dry run failed for ${k} ${LABEL}; not submitting" >&2; exit 1; }
+  bash "${GV}/dryrun_check_v2_1.sh" "${k}" "${LABEL}" "${URI}" "${SHA}" "${PART}" | tee -a "${L}/dryrun_checks_v2_1.log" | grep -q '^DRYRUN_CHECK_PASS$' \
+    || { echo "dry run failed for ${k} ${LABEL}; not submitting (see logs/gate_v2/dryrun_checks_v2_1.log)" >&2; exit 1; }
   sleep 20
-  out=$(bash "${GV}/submit_gate.sh" "${k}" "${LABEL}" "${URI}" "${SHA}" "${PART}" 2>&1 | grep -v -E 'NumPy|cloud.google.com/iap|^WARNING|^$')
-  echo "${out}" | tee -a "${L}/submissions.log"
+  out=$(bash "${GV}/submit_gate_v2_1.sh" "${k}" "${LABEL}" "${URI}" "${SHA}" "${PART}" 2>&1 | grep -v -E 'NumPy|cloud.google.com/iap|^WARNING|^$')
+  echo "${out}" | tee -a "${L}/submissions_v2_1.log"
   id=$(echo "${out}" | sed -n '/^== submit$/{n;p}' | grep -E '^[0-9]+$' || true)
   [ -n "${id}" ] || { echo "no job id parsed for ${k} ${LABEL}" >&2; exit 1; }
-  echo "${id} ${LABEL} ${k} gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/${LABEL}/${k}" >> "${L}/watch_jobs.txt"
-  echo "$(TZ=America/New_York date '+%F %T %Z') submitted ${k} ${LABEL} job ${id} on ${PART}" | tee -a "${L}/submissions.log"
+  sub=$([ "${k}" = geom ] && echo geom_v2_1 || echo slot)
+  echo "${id} ${LABEL} ${k} gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/${LABEL}/${sub}" >> "${L}/watch_jobs_v2_1.txt"
+  echo "$(TZ=America/New_York date '+%F %T %Z') submitted ${k} ${LABEL} job ${id} on ${PART}" | tee -a "${L}/submissions_v2_1.log"
   sleep 20
 done
-if ! { [ -f "${L}/watchdog.pid" ] && kill -0 "$(cat "${L}/watchdog.pid")" 2>/dev/null; }; then
-  setsid nohup bash "${GV}/watchdog_v2.sh" >> "${L}/watchdog.nohup" 2>&1 < /dev/null &
-  sleep 1; echo "watchdog started pid $(cat "${L}/watchdog.pid")"
+if ! { [ -f "${L}/watchdog_v2_1.pid" ] && kill -0 "$(cat "${L}/watchdog_v2_1.pid")" 2>/dev/null; }; then
+  setsid nohup bash "${GV}/watchdog_v2_1.sh" >> "${L}/watchdog_v2_1.nohup" 2>&1 < /dev/null &
+  sleep 1; echo "watchdog_v2_1 started pid $(cat "${L}/watchdog_v2_1.pid")"
 else
-  echo "watchdog already running pid $(cat "${L}/watchdog.pid")"
+  echo "watchdog_v2_1 already running pid $(cat "${L}/watchdog_v2_1.pid")"
 fi
################ diff -u watchdog_v2.sh watchdog_v2_1.sh
--- watchdog_v2.sh	2026-12-01 06:00:24.174106738 -0500
+++ watchdog_v2_1.sh	2026-12-01 08:42:26.118573801 -0500
@@ -1,8 +1,8 @@
 #!/usr/bin/env bash
-# Detached watchdog for the L8 gate jobs (v2 of watchdog.sh: fast cadence after any job exit or newly registered job;
-# squeue/sacct sections split with awk). One `ssh orchard` poll per cycle covers every registered job.
-#   register:  echo "<jobid> <label> <kind> <out_uri>" >> logs/gate_v2/watch_jobs.txt
-#   start:     setsid nohup bash watchdog_v2.sh >> logs/gate_v2/watchdog.nohup 2>&1 < /dev/null &
+# Detached watchdog for the v2.1 gate jobs: watchdog_v2.sh with its own registry and pid file, so it never shares state
+# with a v2 watchdog. One `ssh orchard` poll per cycle covers every registered job (never more often than once a minute).
+#   register:  echo "<jobid> <label> <kind> <out_uri>" >> logs/gate_v2/watch_jobs_v2_1.txt
+#   start:     setsid nohup bash watchdog_v2_1.sh >> logs/gate_v2/watchdog_v2_1.nohup 2>&1 < /dev/null &
 # Per job it appends to logs/gate_v2/watch_<jobid>_status.txt: time (ET), squeue/sacct state, node, the job's GCS log
 # size and last line; a terminal sacct state ends the file with "WATCH_EXIT <state> <exitcode> elapsed=<t>".
 # Cadence: 60 s while any job is pending, younger than 10 min running, new, just exited, or showed no new log output at
@@ -10,9 +10,9 @@
 set -uo pipefail
 WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
 L="${WS}/logs/gate_v2"
-REG="${L}/watch_jobs.txt"
+REG="${L}/watch_jobs_v2_1.txt"
 G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
-PIDF="${L}/watchdog.pid"
+PIDF="${L}/watchdog_v2_1.pid"
 echo $$ > "${PIDF}"
 declare -A LASTSIZE STALL SEEN
 while true; do
@@ -23,7 +23,7 @@
     if [ -f "${st}" ] && tail -n 1 "${st}" | grep -q '^WATCH_EXIT'; then continue; fi
     live+=("${id}|${label}|${kind}|${uri}")
   done < <(cat "${REG}" 2>/dev/null)
-  if [ "${#live[@]}" -eq 0 ]; then echo "$(TZ=America/New_York date '+%F %T %Z') no live jobs; watchdog exits"; break; fi
+  if [ "${#live[@]}" -eq 0 ]; then echo "$(TZ=America/New_York date '+%F %T %Z') no live jobs; watchdog_v2_1 exits"; break; fi
   ids=$(printf '%s\n' "${live[@]}" | cut -d'|' -f1 | paste -sd,)
   snap=$(timeout 90 ssh orchard "squeue -j ${ids} -h -o '%i|%T|%M|%R' 2>/dev/null; echo '==SACCT'; sacct -j ${ids} -X -n -P -o JobID,State,ExitCode,Elapsed,NodeList 2>/dev/null" 2>/dev/null)
   ok=$?
################ new test-only files without a v2 counterpart: test_v2_1_units.py, make_geom_fixtures_v2_1.py, run_v2_1_reference_tests.sh

======================================================================
# MATERIAL 5: unit tests (stage/gate_v2/test_v2_1_units.py)
     1	"""Unit tests of gate_readout_v2_1.py rules that no reference reading exercises (addendum A2.2, A3.1-A3.2, A4.6).
     2	
     3	SYNTHETIC inputs only: a stub arm whose parsed answers are set by the test (no prediction file, no scoring, no gold read
     4	except the manifest's categories that t3() uses to group items). Prints one line per case and UNIT_TESTS_PASS or
     5	UNIT_TESTS_FAIL. Usage: python3 -B -I test_v2_1_units.py
     6	"""
     7	import importlib.util
     8	import sys
     9	
    10	GV = "/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/gate_v2/gate_readout_v2_1.py"
    11	spec = importlib.util.spec_from_file_location("gr21", GV)
    12	G = importlib.util.module_from_spec(spec)
    13	spec.loader.exec_module(G)
    14	fails = 0
    15	
    16	
    17	def check(name, got, want):
    18	    global fails
    19	    ok = got == want
    20	    fails += 0 if ok else 1
    21	    print(f"{'ok  ' if ok else 'FAIL'} {name}: got {got!r}, want {want!r}")
    22	
    23	
    24	# A3.1-A3.2 outcome mapping
    25	for hs, v3, v4, want in (([], "PASS", "PASS", 1), ([], "FAIL", "PASS", 2), ([], "PASS", "FAIL", 2), (["T4(i)"], "PASS", "PASS", 3),
    26	                         (["T3"], "FAIL", "PENDING", 2), (["T4(ii)"], "PENDING", "PASS", 3), ([], "PENDING", "PASS", None),
    27	                         ([], "INVALID", "PASS", None), ([], "PASS", "INVALID", None), (["T3"], "INVALID", "INVALID", 3)):
    28	    check(f"A3 outcome hs={hs} T4(iii)={v3} T4(iv)={v4}", G.decide_outcome(hs, v3, v4)[0], want)
    29	
    30	# A2.2 allowance: min(max(m, 2 SE), 9)
    31	for m, se, want in ((3, 1.0, 3.0), (3, 2.0, 4.0), (2, 4.4, 8.8), (3, 5.2, 9.0), (4, 6.0, 9.0)):
    32	    check(f"A2.2 allowance m={m} SE={se}", G.qa_allowance(m, se), want)
    33	
    34	# A4.6 boundary on the 385 counting items: 57 answers of 0 pass (14.81%), 58 fail (15.06%); an unparsed answer counts too
    35	E = G.load_scorer(G.DEFAULT_SCORER)
    36	man = G.load_manifest(G.DEFAULT_MANIFEST)
    37	cq = [q for q in man if man[q]["category"] == G.CAT["count"]]
    38	
    39	
    40	class Stub:
    41	    def __init__(self, n_zero, n_unparsed=0):
    42	        self.parsed = {q: None for q in man}
    43	        self.letter = {q: None for q in man if man[q].get("options")}
    44	        self.oor = {q: None for q in man if man[q].get("options")}
    45	        for i, q in enumerate(cq):
    46	            self.parsed[q] = 0 if i < n_zero else (None if i < n_zero + n_unparsed else 2)
    47	
    48	
    49	def none_check(arm):
    50	    return [c for c in G.t3(arm, man, E) if c["id"] == "count_none"][0]["verdict"]
    51	
    52	
    53	check("A4.6 57 zeros of 385", none_check(Stub(57)), "PASS")
    54	check("A4.6 58 zeros of 385", none_check(Stub(58)), "FAIL")
    55	check("A4.6 50 zeros + 8 unparsed", none_check(Stub(50, 8)), "FAIL")
    56	check("A4.6 2.5 is outside every stratum", G.t3(type("S", (), {"parsed": {**Stub(0).parsed, **{q: 2.5 for q in cq[:58]}},
    57	                                                                "letter": Stub(0).letter, "oor": Stub(0).oor})(), man, E)[4]["verdict"], "FAIL")
    58	print("UNIT_TESTS_PASS" if fails == 0 else f"UNIT_TESTS_FAIL ({fails})")
    59	sys.exit(1 if fails else 0)

======================================================================
# MATERIAL 6: reference test summary (logs/gate_v2/v2_1_tests/20261201T162552Z/SUMMARY.md)
# v2.1 reference tests (2026-12-01 11:25:52 EST; host trinity-2-18)

- **G1_parent_v2run_vs_v11_v2run** (rc 0, as expected): parent vs v1.1 on the v2 runs 178400/178395: no Hab90 per-episode values, so INVALID by default (A1.3-A1.4)
    T4(iii) v2.1: INVALID (hab90_fovfix_absrel: per-unit values missing for candidate; re-run the geometry job once with gate_job_body_v2_1.sh under a new label (A1.4, A3.2); hab90_fovfix_delta1: per-unit values missing for candidate; re-run the geometry job once with gate_job_body_v2_1.sh under a new label (A1.4, A3.2))
- **G1f_same_with_tolerance_fallback** (rc 0, as expected): the same pair with --fallback-tolerance-only (A1.4): Hab90 judged by tolerance alone, K1 delta1 +0.00522 passes on its 0.0064 allowance
    T4(iii) v2.1: PASS
- G2: SKIPPED (parent v2.1 re-run 178443 not on GCS)
- **G3_v11_rerun_vs_v11_v2run** (rc 0, as expected): v1.1 re-run 178441 as candidate vs v1.1 v2 run 178395 with --fallback-tolerance-only (the v2 run has no Hab90 per-episode values)
    T4(iii) v2.1: PASS
- **G3b_v11_rerun_vs_itself** (rc 0, as expected): v1.1 re-run as candidate vs itself (identity)
    T4(iii) v2.1: PASS
- **S1_fixture** (rc 0, as expected): SYNTHETIC fixture from 20261201T162552Z/geom_v2_1_v11_9d0dbf45: K1 delta1 lowered by 0.006 on every clip 
    SYNTHETIC fixture /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/v2_1_tests/20261201T162552Z/fixture_S1: K1 delta1 0.888789 (source shifted by -0.006)
- **S1_vs_v11** (rc 0, as expected): SYNTHETIC: fixture S1 as candidate vs the v1.1 re-run 
    T4(iii) v2.1: FAIL (k1_delta1 regressed by 0.006000 > allowance 0.005000 (tol 0.005, SE 0.0))
- **S2_fixture** (rc 0, as expected): SYNTHETIC fixture from s2parent_5529a5a3/geom: K1 delta1 lowered by 0.0015 on every clip 
    SYNTHETIC fixture /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/v2_1_tests/20261201T162552Z/fixture_S2: K1 delta1 0.888073 (source shifted by -0.0015)
- **S2_vs_v11** (rc 0, as expected): SYNTHETIC: fixture S2 as candidate vs the v1.1 re-run --fallback-tolerance-only
    T4(iii) v2.1: FAIL (k1_delta1 regressed by 0.006716 > allowance 0.006401 (tol 0.005, SE 0.0032002710327563907))
- **S3_fixture** (rc 0, as expected): SYNTHETIC fixture from s2parent_5529a5a3/geom: K1 delta1 lowered by 0.005 on every clip 
    SYNTHETIC fixture /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/v2_1_tests/20261201T162552Z/fixture_S3: K1 delta1 0.884573 (source shifted by -0.005)
- **S3_vs_v11** (rc 0, as expected): SYNTHETIC: fixture S3 as candidate vs the v1.1 re-run --fallback-tolerance-only
    T4(iii) v2.1: FAIL (k1_delta1 regressed by 0.010216 > allowance 0.006401 (tol 0.005, SE 0.0032002710327563907))
- **S4_fixture** (rc 0, as expected): SYNTHETIC fixture from 20261201T162552Z/geom_v2_1_v11_9d0dbf45: K1 delta1 lowered by 0 on every clip rename_first_clip
    SYNTHETIC fixture /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/v2_1_tests/20261201T162552Z/fixture_S4: K1 delta1 0.894789 (source shifted by -0)
- **S4_vs_v11** (rc 0, as expected): SYNTHETIC: fixture S4 as candidate vs the v1.1 re-run 
    T4(iii) v2.1: INVALID (k1_rot_med_deg: candidate and v1.1 unit ids differ (2 not shared); k1_absrel: candidate and v1.1 unit ids differ (2 not shared); k1_delta1: candidate and v1.1 unit ids differ (2 not shared))
- **S5_fixture** (rc 0, as expected): SYNTHETIC fixture from 20261201T162552Z/geom_v2_1_v11_9d0dbf45: K1 delta1 lowered by 0.012 on every clip scatter:0.06
    SYNTHETIC fixture /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/v2_1_tests/20261201T162552Z/fixture_S5: K1 delta1 0.883922 (source shifted by -0.012)
- **S5_vs_v11** (rc 0, as expected): SYNTHETIC: fixture S5 as candidate vs the v1.1 re-run 
    T4(iii) v2.1: FAIL (k1_delta1 regressed by 0.010868 > allowance 0.010000 (tol 0.005, SE 0.008208958224897004))
- **S6_fixture** (rc 0, as expected): SYNTHETIC fixture from 20261201T162552Z/geom_v2_1_v11_9d0dbf45: K1 delta1 lowered by 0 on every clip nan_first_clip
    SYNTHETIC fixture /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/v2_1_tests/20261201T162552Z/fixture_S6: K1 delta1 0.893878 (source shifted by -0)
- **S6_vs_v11** (rc 0, as expected): SYNTHETIC: fixture S6 as candidate vs the v1.1 re-run 
    T4(iii) v2.1: FAIL (k1_delta1: COVERAGE_LOSS: candidate has no finite delta1 on 1 units where v1.1 has one)
- **S7_fixture** (rc 0, as expected): SYNTHETIC fixture from 20261201T162552Z/geom_v2_1_v11_9d0dbf45: K1 delta1 lowered by 0 on every clip frac_episode_id
    SYNTHETIC fixture /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/v2_1_tests/20261201T162552Z/fixture_S7: K1 delta1 0.894789 (source shifted by -0)
- **S7_vs_v11** (rc 0, as expected): SYNTHETIC: fixture S7 as candidate vs the v1.1 re-run 
    T4(iii) v2.1: INVALID (candidate: Hab90 per-episode rows with a non-integer episode_id or no fovfix mapping; candidate: hab per-unit file has 19 units, expected 20; candidate: Hab90 per-episode nanmean of absrel (0.21904) != reported hab90_fovfix_absrel (0.2176); candidate: Hab90 per-episode nanmean of delta1 (0.64752) != reported hab90_fovfix_delta1 (0.64901); hab90_fovfix_absrel: candidate and v1.1 unit ids differ (1 not shared); hab90_fovfix_delta1: candidate and v1.1 unit ids differ (1 not shared))
- **G4_run_to_run** (rc 0, as expected): run-to-run: v2 job vs v2.1 job on the same weights (K1 per clip, Hab90 reported values)
    RUN_TO_RUN v1.1 178395 vs 178441: rot_med_deg max|diff| 0 over 53 clips (identical: 53); absrel max|diff| 0 over 53 clips (identical: 53); delta1 max|diff| 0 over 53 clips (identical: 53); Hab90 reported (v2 job, v2.1 job) {'hab90_fovfix_absrel': (0.2176, 0.2176), 'hab90_fovfix_delta1': (0.64901, 0.64901)}
    RUN_TO_RUN parent 178400 vs 178443: v2.1 re-run not available
- **SL1_parent_vs_v11** (rc 0, as expected): slot: parent vs v1.1 (slot_compare.py unchanged)
    T4(iv): PASS
- **SL2_v11_vs_v11** (rc 0, as expected): slot: v1.1 vs itself
    T4(iv): PASS
- **U1_unit_tests** (rc 0, as expected): unit tests: A3 outcome mapping, A2.2 allowance, A4.6 boundary (57 pass, 58 fail)
    UNIT_TESTS_PASS
- **Q1_v11_as_candidate** (rc 0, as expected): read-out: v1.1 as the candidate (must still fail the habit checks)
    T4(ii) v2.1: FAIL on object_counting (B0 floor) (the formula reproduces the design table's m for all nine families)
    OUTCOME: REFERENCE TEST (not a gate verdict): 3 DO NOT SEAL: habit or score: T3, T4(i) or T4(ii) fails while neither T4(iii) nor T4(iv) fails (failed: ['T3 (count_eq2 below, count_3to4 below, count_ge5 above, letter_A above, letter_C below, hard_front above)', 'T4(i)', 'T4(ii) (object_counting (B0 floor))'])
- **Q2_parent_as_candidate** (rc 0, as expected): read-out: the old Stage-2 parent as the candidate (should fail for the right reasons only)
    T4(ii) v2.1: FAIL on object_counting (B0 floor), object_size_estimation (B0 floor) (the formula reproduces the design table's m for all nine families)
    OUTCOME: REFERENCE TEST (not a gate verdict): 3 DO NOT SEAL: habit or score: T3, T4(i) or T4(ii) fails while neither T4(iii) nor T4(iv) fails (failed: ['T3 (count_eq2 below, count_3to4 below, count_ge5 above, letter_A above, letter_C below, hard_front above)', 'T4(i)', 'T4(ii) (object_counting (B0 floor), object_size_estimation (B0 floor))'])
- **Q3_b0_as_candidate** (rc 0, as expected): read-out: B0 as the candidate (QA parts only; B0 has no geometry or slots)
    T4(ii) v2.1: FAIL on object_rel_direction_hard (v1.1 floor), object_rel_direction_medium (v1.1 floor), object_rel_distance (v1.1 floor) (the formula reproduces the design table's m for all nine families)
    OUTCOME: REFERENCE TEST (not a gate verdict): 3 DO NOT SEAL: habit or score: T3, T4(i) or T4(ii) fails while neither T4(iii) nor T4(iv) fails (failed: ['T3 (count_eq1 above, count_eq2 below, letter_B above, hard_front above, medium_back below)', 'T4(i)', 'T4(ii) (object_rel_direction_hard (v1.1 floor), object_rel_direction_medium (v1.1 floor), object_rel_distance (v1.1 floor))']; still pending or invalid: ['T4(iii)=PENDING', 'T4(iv)=PENDING'] (a FAIL there would make it outcome 2; the decision not to seal is already final))
- **Q5_no_qa_with_geometry_fail** (rc 0, as expected): QA predictions unavailable, geometry FAIL (SYNTHETIC S1 verdict, bound to v1.1's sha): outcome 2 is still decided (A3.2)
    OUTCOME: 2 DO NOT SEAL: geometry or slot: T4(iii) or T4(iv) fails, whatever else fails (T4(iii)=FAIL T4(iv)=PASS; QA checks unavailable)
- **Q6_no_qa_geometry_pass** (rc 0, as expected): QA predictions unavailable, geometry and slot PASS: PENDING, never a seal (A3.2)
    OUTCOME: PENDING (QA checks unavailable: test: predictions withheld; T4(iii)=PASS T4(iv)=PASS). Fetch or repair the candidate's R0-dev predictions and run the verdict again; a completed R0-dev evaluation is never repeated (design 261).
- **Q4_v2_geom_verdict_refused** (rc 0, as expected): read-out: a v2 geometry verdict (kind gate_v2_geom_verdict) is not counted
    T4(ii) v2.1: FAIL on object_counting (B0 floor), object_size_estimation (B0 floor) (the formula reproduces the design table's m for all nine families)
    OUTCOME: REFERENCE TEST (not a gate verdict): 3 DO NOT SEAL: habit or score: T3, T4(i) or T4(ii) fails while neither T4(iii) nor T4(iv) fails (failed: ['T3 (count_eq2 below, count_3to4 below, count_ge5 above, letter_A above, letter_C below, hard_front above)', 'T4(i)', 'T4(ii) (object_counting (B0 floor), object_size_estimation (B0 floor))']; still pending or invalid: ['T4(iii)=INVALID'] (a FAIL there would make it outcome 2; the decision not to seal is already final))

ALL_TESTS_PASS
tests written to /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/v2_1_tests/20261201T162552Z
