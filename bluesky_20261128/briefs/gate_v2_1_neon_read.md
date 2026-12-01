# Read-only review: gate v2.1 addendum and its tooling (lane spatial_v2_v11/gate_v2_1_neon_read)

You are an independent reviewer from a different model family. Read files only; write nothing, run nothing. Paths are
relative to /scratch/jjyeung/orch_home_distill/bluesky_20261128/ (your working directory). Read only the files listed
below. Do not open anything whose name contains `v12` or that lives under `s2_v12_lm` (none should exist; if one does,
say so and do not read it).

## Situation
A model checkpoint (v1.1, weights sha 9d0dbf45) missed its question-answering goal because of gaps in its QA training rows.
Both of its last two training stages are being redone on rebuilt rows (path "Y" in the design). The result, v1.2b,
becomes the single checkpoint that robot-manipulation and navigation fine-tunes start from, so it is sealed only if it
passes a gate written down before any candidate existed: `reports/design_s3_redo_v2.md` section 5.4 (T3 habit checks),
5.5 (T4: (i) +1.0 macro gain over v1.1 on the R0-dev dev set, (ii) per-family non-regression, (iii) geometry
non-regression vs v1.1 with tolerances 0.5 deg / 0.005 / 0.005, (iv) slot-shuffle non-regression) and 5.6. The gate
tooling was built and run on three reference models: v1.1, its Stage-2 parent (5529a5a3) and the plain backbone B0
(`reports/receipt_gate_v2_tooling.md`, sections 3 and 6). The reference readings exposed three problems:
1. Geometry tolerances are about one training run's movement: read as a candidate, v1.1's own parent fails K1 delta1
   by 0.00522 against a 0.005 tolerance.
2. Per-family non-regression against v1.1 may penalise the loss of a label shortcut that the rebuilt rows remove, and
   the per-family margins (2-4 points) are about the size of the parent-to-v1.1 differences.
3. The outcome table assumed only Stage-3 was redone.
The addendum `reports/design_s3_redo_v2_1_gate_addendum.md` amends the gate (A1 geometry, A2 per-family, A3 outcomes,
A4 rulings on 14 readings plus one new T3 statistic, A5 slot margin unchanged). The new tooling sits beside the old files
in `stage/gate_v2/` with `_v2_1` in the name; the old files are unchanged.

## Rules the amendments had to follow
- Every change must be justified from the design's purpose, from the reference models' readings, or from measurement
  noise. No change may depend on, or be chosen in anticipation of, how the candidate is expected to score. Each
  amendment must state what it makes easier to pass and what it makes harder.
- No reading of the new Stage-2 checkpoint or of v1.2b may exist or be looked at before the addendum is final.
- R0-dev is read once per candidate, nothing tuned on it; the six evaluation benchmarks are not touched.

## Read
1. `reports/design_s3_redo_v2_1_gate_addendum.md` (all of it).
2. `reports/design_s3_redo_v2.md` lines 323-420 (sections 5.4-5.6) and lines 228-264 (section 4).
3. `reports/receipt_gate_v2_tooling.md` sections 3 and 6.
4. `logs/gate_v2/v2_1_tests/tooling_v2_to_v2_1.diff` (unified diff of every v2.1 file against its v2 counterpart).
5. As needed, the full new files: `stage/gate_v2/geom_compare_v2_1.py`, `stage/gate_v2/gate_readout_v2_1.py`,
   `stage/gate_v2/gate_verdict_v2_1.sh`, `stage/gate_v2/gate_job_body_v2_1.sh`, `stage/gate_v2/submit_gate_v2_1.sh`,
   `stage/gate_v2/dryrun_check_v2_1.sh`, `stage/gate_v2/run_gate_jobs_v2_1.sh`.
6. The test summary `logs/gate_v2/v2_1_tests/20261201T135708Z/SUMMARY.md` and, if needed, single test outputs in that
   directory (a preliminary run: the two v2.1 geometry re-runs, Orchard jobs 178441 and 178443, were still queued, so
   tests G2, G3 and S1-S3 are skipped there).
Placeholders in capitals in the addendum (HAB_*, RERUN_SENTENCE, GEOM_REF_TABLE, GEOM_DAMAGE_TABLE, REF_OUTCOME_TABLE,
FINAL_TEST_DIR, E2E_DIR, CROSSCHECK_SECTION, TIMELINE_SECTION) are filled from those re-runs and from this review; judge
the rules, the reasoning, the code and every number that is already present. `SE_REF` for the two Hab90 metrics in
geom_compare_v2_1.py is None until the re-runs land; it is then frozen from them.

## Question
Does any amendment make the gate easier to pass in a way not justified by measurement noise or by the design's purpose,
and does the code implement the addendum exactly? Check in particular: the A1 allowance min(max(tol, 2 SE), 2 tol) and
its bootstrap; the A2 two-floor rule max(m, 2 SE) against v1.1 and B0, the room-size exemption from the B0 floor and
the absence of a cap; the A4.6 counting statistic; the A3 outcome mapping including PENDING/INVALID; whether any
number in the addendum disagrees with the code or the test outputs; and any way the amended gate could now pass a
damaged checkpoint or fail a healthy one that the addendum does not acknowledge.

## Answer format (at most 40 lines, plain text)
Line 1: `VERDICT: OK` or `VERDICT: ISSUES`.
Then one line per amendment (A1, A2, A3, A4, A5): `A<n>: justified | not justified | partly` and one sentence why.
Then numbered findings, most serious first, each with severity (BLOCKING or MINOR), the file and line, what is wrong
and the smallest fix. Do not restate the addendum.
