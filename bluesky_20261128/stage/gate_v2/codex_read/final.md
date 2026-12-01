**The current procedure can print “Seal v1.2” without geometry or slot evidence from v1.2.** I reproduced this in memory by giving the readout a distinguishable synthetic QA candidate that passed T3 and T4(i)/(ii), together with the saved **v1.1 self-comparison** verdicts. It printed row 1. The readout checks only the word `PASS` in each verdict. The candidate’s checkpoint identity never enters that decision. [gate_readout_v2.py:399](/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/gate_v2/gate_readout_v2.py:399) · [row 1 decision](/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/gate_v2/gate_readout_v2.py:427)

I used local reads and in-memory CPU probes. I created, changed, and deleted no files and ran no GPU or remote commands.

### 1. T3, T4(i)/(ii), and the flag

| Condition | Finding and evidence |
|---|---|
| T3(a), counting | All four printed bands match, including the 15% upper limit for `{1}`. The denominator is all 385 items. The code counts `3.5` in `{3–4}`, despite the docstring also saying non-integers below 5 fall outside. `design_s3_redo_v2.md:324–331`, `gate_readout_v2.py:18–19,49–54,183–193`. |
| T3(b), letters | The code uses the printed centers 30.8, 30.8, 22.1, 16.3 and ±5 pp. Those differ at attainable boundaries from the design’s formula using each item’s option count. For example, 395 A answers out of 1,103 pass the exact uniform-center band and fail the printed-center band. The same applies to 395 B or 299 C. The code already computes the exact centers for the composition check. `design_s3_redo_v2.md:336–338`, `gate_readout_v2.py:57–59,196–209,273–277`. |
| T3(b), out-of-range | The nominal bound is inclusive 1%. The code divides by **1,103 lettered items**. The design says “lettered answers,” which also admits a parsed-answer denominator. With 11 out-of-range and four unparsed responses, `11/1103` passes and `11/1099` fails. R1 discloses the choice. An unoffered C on an A/B item also increments the overall C share. `design_s3_redo_v2.md:338`, `gate_readout_v2.py:16–17,198–214`. |
| T3(c)–(f) | Room size is exempt from T3 and included in T4(ii). Object-size median 26–104 cm, `<25` share 6.8–36.8%, `≥200` share 1–31%, hard front share 41.3–71.3%, medium back share 13.9–43.9%, and absolute-distance median 1.09–4.36 m all match the printed design. Shares use all family items. Medians use parsed numbers. `design_s3_redo_v2.md:344–359`, `gate_readout_v2.py:63–74,216–261,380–387`. |
| T4(i)/(ii) | The code uses the registry macro for the +1.0 gain and `ceil(3.7 × sqrt(80/n))` for all nine reference families. The margins reproduce 3/2/4 as specified. It subtracts **four-decimal reported scores**, so a raw macro gain can cross the decision boundary on rounding. For example, from a zero-score baseline, total score improvements of 0.1 on the 293 size items and 26 on the 290 distance items give a raw nine-family gain of `0.99996077` pp and a registry gain of `1.0000`. The registry reading is defensible under line 362. `gate_readout_v2.py:300–301,371–387`, `eval_7bench_qa.py:1435–1446`. |
| B0 flag | The metric is item-pooled, the nominal inequality is `< +3.0`, the macro difference is printed, and the flag does not affect the outcome. The code subtracts rounded micros. The cited reference subtracts unrounded means before comparison. Both allow `1e-9` at the boundary. Missing B0 prints `PENDING`. The optional camera-motion flag in §4 is a separate measurement. `design_s3_redo_v2.md:266–272,400–401`, `gate_readout_v2.py:390–397`, `eval_g3_gate.py:98–118`. |

The readout expands T3 bands and the T4(i)/(ii) boundaries by `1e-9`, and flags below `3.0 − 1e-9`. These are literal deviations from the printed inequalities. The extra checks are input-integrity checks: manifest SHA, item and letter counts, composition agreement, duplicate/missing/extra prediction IDs, stored-score agreement, and formula/table agreement. They do not add a new model-performance threshold. `gate_readout_v2.py:132–145,155–171,210–212,296,322–345,374–395`.

### 2. Silent readings beyond R1–R6

The other consequential choices are the rounded uniform centers and score arithmetic above, counting unoffered A–D responses in their marginal letter shares, and interpreting numeric answers in the requested unit without converting an explicit alternative unit. For example, `0.52 m` contributes `0.52` to the object-size median in **cm**. That follows the canonical numeric scorer. `gate_readout_v2.py:165–171,199–209,223–233,256–261`, `eval_7bench_qa.py:327–349`.

An empty median is also assigned the direction **below**. If the candidate and parent both have no parsed distances, the code can call that a shared low-distance habit. An unavailable measurement establishes no direction. Missing geometry/slot evidence can also produce a definitive row 2 before the higher-precedence row 5 is resolved. `gate_readout_v2.py:144–149,258–262,398–430`.

### 3. Widened letter parsing

Widening works for a single unambiguous out-of-range letter. It does **not** preserve every in-range scorer answer. I ran both parsers on these two-option examples. The marker branch filters by the allowed alphabet *before* deciding whether it found exactly one letter. It also returns before the later ambiguity and prose checks. `eval_7bench_qa.py:295–323,417–420`, `gate_readout_v2.py:165–170`.

| Response on an A/B item | Scorer | Widened |
|---|---:|---:|
| `D` | None | D |
| `Answer: A. Answer: E.` | A | None |
| `A chair is on the left` | None | None |
| `Answer: A chair is on the left` | A | A |
| `I Think it is A` | None | I |
| `A or B` or `AB` | None | None |
| `Answer: A or B` | A | A |

An exact match to a single option’s text is deliberately accepted, including `A chair` when one option is `chair`. I found **zero** narrow/wide differences on the 1,103 stored v1.1 responses. The counterexamples matter for a new checkpoint because the widened result drives both the letter shares and direction-option text. `eval_7bench_qa.py:319–323`, `gate_readout_v2.py:196–209,237–252`.

### 4. Outcome mapping

With complete evidence, the code gives geometry/slot failure first priority (row 5). Otherwise, any T3 failure goes to row 2 if **every** failed statistic matches the parent’s failure direction, and row 3 otherwise. This takes priority over T4(i)/(ii). If T3 passes, a gain or family failure gives row 4; all four T4 passes give row 1. The X/Y action strings match the table. `gate_readout_v2.py:90–103,409–435`, `design_s3_redo_v2.md:403–410`.

A concrete disagreement: suppose **only count `{2}` is below band** for both candidate and parent, and all T4 checks pass. The code selects **row 2, redo Stage-2 under X**. Reading the named statistics as binding puts `{2}` in **row 3, stop and rethink**. R5 discloses the examples-only interpretation. A second uncovered case is a parent failure on the *opposite* side. The code selects row 3 and says the parent passed. The stop action is conservative, but its stated premise is false. `design_s3_redo_v2.md:407–408`, `gate_readout_v2.py:23–26,416–424`.

### 5. Geometry and slot comparators

**Geometry:** All five keys, signs, and tolerances match `eval_g3_gate.py:286–297`. Latency is report-only as required. The literal source rule has a floating-point edge: using the actual reference Hab90 absrel `0.21760`, I supplied `0.22260`. The comparator failed the allowed `+0.005` because subtraction produced `0.0050000000000000044`. I also reproduced `PASS` with a candidate NaN and `PASS` with only one clip and one frame. A JSON `null` instead raises during numeric formatting, including on the purported missing-reference `SKIP` path. `geom_compare.py:38–49,59–76`, `fast_eval.py:60–70,612–616`, `refs/v11_9d0dbf45/geom/geom_summary.json:6–14`.

**Slot:** Clean minus shuffled, `candidate_drop ≥ v1.1_drop − 2.0`, and report-only 10 pp all have the correct signs and units. The code allows `1e-9` at the boundary. It checks agreement between supplied subset hashes, but never checks the registered hash itself. It also includes the optional parent in the pass/fail checks. Changing **only the parent’s seed** made the v1.1 self-comparison fail. The design makes T4(iv) a two-checkpoint decision. `design_s3_redo_v2.md:395–397`, `slot_compare.py:49–68`, `eval_g3_gate.py:201–222`.

### 6. Job body, empty twins, and writes

The submitted geometry body matches the reference invocation: `native_k1` and `habitat_e0`, explicit manifest, frames, GT, exclusions and Habitat NPZ, with `--bundle-dir` in both subprocesses. Both evaluation paths cold-load the bundle and call `eval()`. The summary extracts the same five source fields. `gate_job_body.sh:89–102,123–148`, `eval_g3_gate.py:226–244,260–276`, `fast_eval.py:354–360,506–522`. I also checked that all 11 saved non-payload job scripts end in the reviewed body.

The slot job supplies the fixed subset, `--shuffle-on r0`, seed 0, 16 views, 32 tokens, bf16, and the real bundle. Empty twins contribute no clean or shuffled item. The drop is computed on the shuffled R0 qids paired against their own clean scores. The missing baseline and empty twins affect other sub-gates and the overall exit status. The latency override is inert because the slot invocation leaves geometry disabled. I independently recomputed **43.71 − 41.99 = 1.72 pp** from the saved rows. Both runs had exactly the prescribed 1,000 qids, and all 1,000 clean prediction texts matched their full-evaluation counterparts. `gate_job_body.sh:108–118,170–189`, `eval_g3_gate.py:201–219,452–474`, `refs/v11_9d0dbf45/slot/g3_gate_receipt.json:76–96`.

The job body contains no explicit file deletion. Its EXIT trap **does** clean up a process by killing its own log mirror. Its explicit persistent output destinations are `/tmp` and GCS; the credential copy reads `/project` and writes under `/tmp`. The controller scripts separately write job scripts, downloads, watchdog state and reports under `/scratch`. This was a source review, not a system-call trace of library writes. `gate_job_body.sh:27–43,160–164,191–195`, `submit_gate.sh:28–48`, `watchdog_v2.sh:12–16`, `gate_verdict.sh:16–29,42–57`.

### 7. Fixed subset

**Yes.** Membership depends only on UTF-8 SHA-256 of `slot subset v1|` followed by the manifest `qid`. The generator takes the lowest 1,000 hashes and emits the original rows in manifest order. It reads whole records to copy them, but answer fields never enter selection. I reproduced both the subset bytes and the qid list in memory. The resulting SHA-256 is `9c2a88dfd1fcfd169f42397d13117f954044f55e7647f04d3a04796dd2610a64`, also recorded by the actual slot job. `make_slot_subset.py:17–36,44–48`, `inputs/slot_subset_v1.jsonl.sha256:1`, `refs/v11_9d0dbf45/slot/g3_gate_receipt.json:91–96`.

### 8. What the self-test establishes

The saved v1.1 report correctly shows six T3 failures, zero macro gain, nine per-family passes, and geometry and slot self-comparison passes. It ends **PENDING**. Parent R0 predictions and B0 were absent, so this run exercised neither the row 2/3 split nor the B0 flag. It also did not exercise candidate identity binding. [Saved self-comparison, lines 84–111](/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/gate_v2/verdict_v11_9d0dbf45/verdict_v11_9d0dbf45_20261201T115506Z.md:84)

VERDICT: ISSUES

1. **A different checkpoint’s PASS can seal the candidate.** Bind each verdict to its kind, candidate and reference bundle SHAs, input hashes, and successful comparison run. Verify those identities against the QA headers before issuing row 1. `gate_readout_v2.py:339–345,398–405,427–428`, `geom_compare.py:78–82`, `slot_compare.py:83–89`.
2. **Stale files and masked errors can survive a verdict rerun.** The wrapper reuses nonempty label-keyed files, selects the first matching tar, continues after comparator failures, and passes old verdict JSONs if present. Its final `echo` can return success after a failed readout. Use a fresh invocation directory, select an explicit receipt, propagate command failures, and consume only verdicts produced successfully in that invocation. `gate_verdict.sh:9,16–30,42–57`.
3. **Invalid or incomplete geometry can pass.** Require finite values for all five gated metrics and verify the prescribed cohort, including 53 K1 captures and 100 Habitat frames in 20 episodes. Render missing values safely and mark the measurement invalid. Compare the stated decimal boundary at the metric’s precision. `geom_compare.py:47–49,59–76`, `gate_job_body.sh:150–158`, `design_s3_redo_v2.md:377–385`.
4. **T4 trusts stored category labels after rescoring against the manifest.** Swapping category labels between prediction rows can change macro and family scores while preserving every qid, score, and family count. Aggregate the recomputed scores using manifest categories and verify all nine families explicitly. `gate_readout_v2.py:155–171,380–387`, `eval_7bench_qa.py:1434–1445`.
5. **The widened parser can discard a scorer-valid answer or invent an out-of-range letter from prose.** Preserve canonical in-range parses. On a canonical miss, recognize only an unambiguous explicit out-of-range response. Keep ambiguous and unparsed responses visible, and specify the denominator and treatment of unoffered A–D letters. `gate_readout_v2.py:165–170,196–214,237–243`, `eval_7bench_qa.py:299–323`.
6. **Row 2 can trigger before geometry/slot finishes, or from an undefined median.** Keep the X redo decision provisional while a higher-priority result is pending. Give unavailable medians their own state. Record a ruling on the named row-2 statistics and report opposite-direction parent failures accurately. `gate_readout_v2.py:144–149,398–424`, `design_s3_redo_v2.md:407–410`.
7. **Slot validation can accept a shared wrong subset and reject a valid comparison because of the parent.** Pin the independently verified subset hash for both required arms. Treat a parent discrepancy as a reporting issue separate from candidate-versus-v1.1 T4(iv). `slot_compare.py:49–65`, `inputs/slot_subset_v1.jsonl.sha256:1`.
8. **Rounded and formula-derived thresholds give different decisions.** Record which authority controls the attainable letter-share edges and macro precision. Use the registered arithmetic consistently, compare unrounded values where the formula governs, and round for display. Reconcile the contradictory fractional-count wording at the same time. `gate_readout_v2.py:18–19,57–59,185–186,199–205,373–395`, `eval_7bench_qa.py:1437–1445`.
9. **The dry-run wrapper can report PASS after scheduler validation fails.** `sbatch --test-only` suppresses its exit status, and the checker requires only a banner, a queue marker, and no observed new jobs. Preserve and require successful test-only and queue-query statuses before submitting. `submit_gate.sh:53–58`, `dryrun_check.sh:10–23`, `run_gate_jobs.sh:11–17`.