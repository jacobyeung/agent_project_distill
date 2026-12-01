# Receipt: L8 `spatial_v2_v11/geom_slot_gate` (gate tooling for the v1.2 seal)

Status: 2026-12-01 08:35 ET. Tooling built and proven; reference readings for v1.1 and the Stage-2 parent complete; read-out tested on v1.1, the parent and B0.
Specification: `reports/design_s3_redo_v2.md` (the "design") sections 4, 5.4 (T3), 5.5 (T4), 5.6 and the L8 row of section 8.
Working directory `stage/gate_v2/`; logs `logs/gate_v2/`; GCS `gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/`.
No repository file was edited; the jobs run the sealed R0-dev code tar (`spatial_v2_code_s3_v11_r0dev.tar.zst`, sha `b78cf62f…`), whose `eval_g3_gate.py` and `fast_eval.py` are byte-identical to `/scratch/jjyeung/repo_distill_push/spatial_v2/`.

## 1. What was built
| File (`stage/gate_v2/`) | Role |
|---|---|
| `gate_readout_v2.py` | T3 and the R0-dev parts of T4 (gain, per-family non-regression, the +3.0 micro flag) from stored predictions, re-scored with the evaluation code's own scorer (`eval_7bench_qa.py` loaded by path); prints each check with inputs and PASS/FAIL, then the outcome mapped to the design's action rows. Every threshold is a named constant citing its design line. |
| `geom_compare.py` | T4(iii): candidate vs v1.1 with `eval_g3_gate.py`'s tolerances (read from the file, lines 48-57) and its rule (lines 286-297); latency reported, not gated; parent printed beside. |
| `slot_compare.py` | T4(iv): candidate drop ≥ v1.1 drop − 2.0 pp; the absolute 10 pp reported, not gated; checks same subset, seed and n; optional run-to-run comparison. |
| `make_slot_subset.py`, `inputs/` (also `gs://…/gate_v2/inputs/`) | The fixed 1,000-item subset `slot_subset_v1.jsonl` (sha `9c2a88df…`) and an empty `dev_twins_empty.jsonl`. |
| `gate_job_body.sh` | Orchard job body: `KIND=geom` (fast_eval `native_k1` + `habitat_e0` on the cold-loaded bundle, exactly the two calls `eval_g3_gate.gate_geometry` makes), `KIND=slot` (`eval_g3_gate.py gate --shuffle-on r0` on the subset), `KIND=setup` (CPU proof). All inputs sha-checked; writes only node-local `/tmp` and GCS; no cleanup lines. |
| `submit_gate.sh`, `dryrun_check.sh` | Submit wrapper (`ssh orchard 'bash -s'`, `sbatch` from stdin, 1 GPU, `--time=01:30:00`, `--no-requeue`, `preempt` or `general`, never `advanced`) and the self-checking dry run (first non-warning line `DRY RUN (not submitted):`, `sbatch --test-only`, no new `a15_gv2` job). |
| `run_gate_jobs.sh` | Dry run + submit + watchdog registration for geom and slot of one bundle. |
| `watchdog_v2.sh` | Detached watchdog: one `ssh orchard` poll per cycle for all registered jobs; per-job status `logs/gate_v2/watch_<job>_status.txt` ending `WATCH_EXIT <sacct state>`. (`watchdog.sh` v1 had a cadence bug: after a job exit it slept 300 s; replaced at 06:00.) |
| `gate_verdict.sh` | Fetches the candidate's R0-dev predictions, geometry and slot summaries plus the references, runs the three scripts in a fresh directory, saves `logs/gate_v2/verdict_<label>/<UTC>/verdict.md`; exits non-zero on any failed step. |

**Slot subset rule.** The 1,000 items of `r0_dev.jsonl` (sha `11b531c8…`) with the lowest `sha256("slot subset v1|" + qid)`, where qid is the manifest's `qid` field (`r0_dev:r0_<hex>`, the two duplicated source qids suffixed `.1`/`.2`), i.e. the key every prediction row carries. Item ids only, never answers; rows kept in manifest order. Composition: counting 180, object size 127, abs distance 144, rel distance 125, appearance order 120, direction easy 82 / medium 87 / hard 95, room size 40; 509 lettered.

**Slot job and the gate script.** `eval_g3_gate.py` requires `--dev-twins-jsonl` and would evaluate all of its items; the job passes an empty file, so only the 1,000 R0-dev items are read (none and shuffle). Its `r0_dev_delta` and `dev_twins` sub-gates then FAIL by construction and the script exits 1; the wrapper accepts exit 1 only with a receipt. Only `slot_shuffle_drop` is read. `--latency-max-p95-ms 1e9` overrides the latency limit (moot here: the script's latency check lives in its geometry sub-gate, which the slot job does not run). Other flags match the R0-dev evaluation: `--input-builder spatial_v2.stage3_data:build_zero_tool_eval_inputs --num-views 16 --max-new-tokens 32 --dtype bf16 --shuffle-seed 0`.

## 2. Proof before any GPU job
CPU job **178392** (Orchard `preempt`, no GPU, 3 min 49 s, COMPLETED 0:0; log `gs://…/gate_v2/setup_check/job_178392.log`) staged and sha-checked every geom and slot input (code tar, `da3_src`/`da3_deps`, `k1_stage2_bundle.tar`, Hab90 npz, R0-dev media, subset, the 43 GB parent bundle), ran the imports, built the K1-heldout split as fast_eval does (**53 captures, 50 rooms**, all 53 clips loaded and collated), read Hab90 (**100 frames, 20 episodes**), ran `fast_eval --mode habitat_e0 --tiny` end to end on CPU with the real npz, loaded the subset with the gate's loader and passed media preflight (1,000/1,000), ran `verify_sealed_bundle` on the manifest-less parent bundle (2,238 tensors, GDN 72/72), built bundle-tokenizer inputs for 24 items, and ran `eval_g3_gate.py` end to end with a mock model on the exact slot argument list (receipt n = 1,000). Last line: `GATE_SETUP_OK job=178392 … elapsed=224s`. It found nothing to fix in the job body; the Trinity-side dry-run check needed its warning filter widened to the IAP tunnel's multi-line NumPy warning.

## 3. Reference readings
All four jobs ran once on Orchard `preempt` with one H100, none preempted, all COMPLETED 0:0, each with a passing dry run and a watchdog (`logs/gate_v2/watch_<job>_status.txt`, each ending `WATCH_EXIT COMPLETED 0:0`). Outputs: `gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/<label>/{geom,slot}/` (copies in `logs/gate_v2/refs/`).

**Geometry (T4(iii) inputs).** Reference = v1.1; the parent is reported beside it.

| Metric | v1.1 `9d0dbf45` (job 178395, community-3, 9 min 08 s) | Stage-2 parent `5529a5a3` (job 178400, community-4, 7 min 58 s) | parent − v1.1 | Tolerance |
|---|---:|---:|---:|---|
| K1-heldout rot_med (deg) | 9.0566 | 9.2705 | +0.2140 | ≤ +0.5 |
| K1-heldout absrel | 0.11421 | 0.11736 | +0.00315 | ≤ +0.005 |
| K1-heldout delta1 | 0.89479 | 0.88957 | **−0.00522** | ≥ −0.005 |
| Hab90 fovfix absrel | 0.21760 | 0.21663 | −0.00097 | ≤ +0.005 |
| Hab90 fovfix delta1 | 0.64901 | 0.65309 | +0.00408 | ≥ −0.005 |
| K1 batch-1 p95 latency (ms, reported only) | 153.8 | 139.6 | | (script limit 150) |

Both bundles report `heads_trained=true` (geometry, slots and LM trained). Absolute numbers are not comparable with training-time metrics (design 546: fast_eval runs the trunk in `legacy` attention without timestamps).

**Slot use (T4(iv) inputs)**, 1,000-item subset, seed 0, item mean of the official score:

| | v1.1 (job 178397, community-3, 39 min 33 s) | parent (job 178402, community-4, 41 min 05 s) |
|---|---:|---:|
| Clean | 43.71 | 42.89 |
| Shuffled | 41.99 | 41.58 |
| **Drop (pp)** | **1.72** (paired bootstrap 95% 0.39-3.08, SE 0.70) | **1.31** (0.10-2.50, SE 0.62) |
| Answers changed by shuffling | 332 / 1,000 | 292 / 1,000 |
| Absolute ≥ 10 pp (reported, not gated) | misses | misses |

So the gate for v1.2 is: drop ≥ 1.72 − 2.0 = **−0.28 pp**.

**Run-to-run.** Each slot job's unshuffled answers equal the same checkpoint's full R0-dev evaluation (L3 jobs 178380 and 178389) on all 1,000 items (1,000/1,000 identical texts, same item mean), so decoding is deterministic across jobs and nodes on this stack. A geometry repeat was not run (each reference job runs once); the K1/Hab90 passes have no sampling (fixed frames, `random_subsample=False`), and latency differs by 14 ms between nodes, so it is noise-prone, as the design treats it.

**What the references imply for v1.2 (reported, not resolved).**
- **Geometry tolerance vs Stage-3 movement.** Read as a candidate against v1.1, the parent itself fails T4(iii) on K1 delta1 (−0.00522 vs −0.005). The one Stage-3 run so far moved K1 delta1 by +0.0052 and Hab90 fovfix delta1 by −0.0041, both near the 0.005 tolerance. A v1.2 trained from the same parent that does not reproduce v1.1's K1 gain would fail T4(iii) without any damage relative to its own parent.
- **Slot margin vs measurement noise.** v1.1's drop is 1.72 pp with SE 0.70 per reading, so the difference of two readings has SE about 1.0 pp against a 2.0 pp margin. Neither checkpoint comes close to the script's 10 pp; no QA sentence may say the answers use the slots (design 533-534).
- **R0-dev read-out on the references (`logs/gate_v2/readout_v11_self.md`, `logs/gate_v2/verdict_s2parent_5529a5a3/20261201T132859Z/verdict.md`).** v1.1 and the parent fail the same six T3 statistics in the same direction: counting {2} below (v1.1 2.9%, parent 1.3%; band 39-69), {3-4} below (0.3%, 0.0%), ≥5 above (96.1%, 97.1%; band 1.6-31.6), letter A above (39.7%, 40.1%; band 25.8-35.8), letter C below (15.8%, 14.0%; band 17.1-27.1), hard front-left+front-right above (71.9%, 71.4%; band 41.3-71.3). They pass {1}, letters B and D, out-of-range letters (0), object size (median 27.8 / 29.3 cm; <25 cm 18.4 / 11.6%; ≥2 m 22.2 / 21.8%), medium "back" (25.3 / 22.2%) and distance median (1.94 / 1.38 m). The gate therefore fails v1.1 on counting, as it must. Macro: v1.1 44.71, parent 44.39. As a candidate against v1.1, the parent would also fail T4(ii) on absolute distance (−2.41 vs m = 2) and direction hard (−3.12 vs m = 3), so the per-family margins are about the size of one Stage-3 run's movement.
- **B0 (`b0_prefill32`, identity `017d6fcd…`; full verdict `logs/gate_v2/verdict_s2parent_5529a5a3/20261201T132859Z/verdict.md`).** B0 fails T3 on a different set: counting {1} above (26.0%), {2} below (36.9%), letter B above (43.3%), hard front above (98.4%), medium "back" below (1.0%); it has one out-of-range letter (0.09%, passes). The hard front-left/front-right excess is common to all three arms. Flag inputs: R0-dev micro v1.1 43.20, parent 42.64, B0 44.08; macro v1.1 44.71, parent 44.39, B0 44.39. So v1.2 needs micro ≥ 47.08 to clear the +3.0 flag over B0 (v1.1 is −0.88 below B0 on micro).
- **End-to-end procedure test.** `gate_verdict.sh` with the parent as the candidate (all references present) reads: T3 FAIL on the six parent-held statistics, T4(i) FAIL (−0.32), T4(ii) FAIL (distance, hard), T4(iii) FAIL (K1 delta1), T4(iv) PASS (1.31 ≥ −0.28), flag raised (−1.43 micro vs B0), OUTCOME row 5.

## 4. Design claims about cost and inputs
| Design claim (5.5 (iii)/(iv), section 8 L8 row) | Finding |
|---|---|
| fast_eval needs no Python change, only a submit wrapper | **Held.** Both modes ran unmodified on the cold-loaded bundles (jobs 178395, 178400). |
| Inputs on GCS: `k1_stage2_bundle.tar`, Hab90 npz, `da3_src`/`da3_deps` | **Held**, every one with a matching `.sha256` sidecar. The bundle cold load needs no DA3 weights (`skip_pretrained_load=True`). K1-heldout = 53 captures on 50 rooms; Hab90 = 100 frames in 20 episodes (the npz has no `episode_ids`; fast_eval's fallback groups frames by 5). |
| About 15 min per checkpoint (geometry) | **Held, faster:** 7 min 58 s and 9 min (job wall). Staging + bundle sha 1.7-2.5 min; each mode cold-loads and sha-checks the 43 GB bundle again (~3 min each); the K1 pass itself is 15-21 s. |
| Slot check on 1,000 items about 45 min | **Held:** 39 min 30 s job wall for v1.1 (2,000 generations at ~1.05 s each after ~1.5 min staging + ~4 min verify/cold load). |
| Nobody had run either on a bundle end to end | Both now have (references below). |
| Queue | `preempt` 1-GPU jobs waited 9 min (178395), 10 min (178397), 30 min (178400) and 29 min (178402); none was preempted. `general` was full (`sbatch --test-only`: `QOSMaxSubmitJobPerUserLimit`) and was not used. |

## 5. Gate procedure for a new bundle
Given the new bundle's GCS prefix `<URI>` (holding `model_consolidated.safetensors`, `dtype_manifest.json`, `model_config.json`, `tokenizer/`) and weights sha256 `<SHA>`, choose a label such as `v12_<sha8>` and run on Trinity:

```
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128
bash stage/gate_v2/run_gate_jobs.sh v12_<sha8> <URI> <SHA> preempt      # geom + slot: dry-run check, submit, watchdog
#   (use `general` instead of `preempt` once the feeder no longer fills it; never `advanced`)
#   status: logs/gate_v2/watch_<jobid>_status.txt (ends WATCH_EXIT <state>); outputs gs://…/gate_v2/v12_<sha8>/{geom,slot}/
# after the two jobs and the candidate's R0-dev evaluation (L7, orchard_eval_qa_launch.sh BENCHMARKS=r0_dev) finish:
bash stage/gate_v2/gate_verdict.sh v12_<sha8> <SHA> <candidate R0-dev eval GCS_OUT_URI>
#   -> logs/gate_v2/verdict_v12_<sha8>/<UTC>/verdict.md : T4(iii), T4(iv), T3, T4(i)/(ii), flag, OUTCOME row and actions
```
Expected wall time: queue wait (preempt today 9-30 min) + geometry ~9 min and slot ~40 min running in parallel on two GPUs, so about 40 min plus queue; the verdict script takes about 1 min. The R0-dev evaluation itself (2,169 items, 1 GPU) took 38 min for v1.1 and is L7's job. A preempted job is resubmitted once with the same command and `geom` or `slot` as the fifth argument.

## 6. Ambiguities in sections 5.4-5.5 (readings applied, flagged, not silently resolved)
Each item quotes the design, states the reading the tooling applies, and why it matters. The orchestrator should confirm or overrule each before v1.2 is read; changing a reading changes no threshold.

1. **Which "qid" the slot subset hashes.** Design 395: "the items with the lowest sha256(`"slot subset v1|"` + qid)". The manifest qid is `r0_dev:r0_<hex>`; the source question file's is `r0_<hex>`. The two readings pick different subsets (458 of 1,000 items shared). Applied: the manifest qid, the key on every prediction row. Proposed: confirm.
2. **Share denominators.** Design 324 "The predicted share in each stratum", 337 "Each letter's predicted share", 353-354 option-text shares. Applied: the family's items (385, 1,103, 192, 194, 293), so an unparsed answer lowers every share. The parsed-only share is printed beside each. Today unparsed = 0 for v1.1, so the readings agree.
3. **"lettered answers".** Design 338: "Letters the item does not offer must stay at or below 1% of lettered answers." Applied: the 1,103 lettered items. The other reading, answers that parse to a letter, can flip a result at the boundary (11/1,103 passes, 11/1,099 fails). The rate under both readings is printed.
4. **Out-of-range letters cannot be computed with the scorer as is.** The scorer's `parse_mcq_letter` returns None for a letter beyond the item's options, so `parsed` never shows one. Applied: when the scorer returns None, an answer whose whole segment is one letter beyond the item's options ("E", "(E).", "Answer: E") counts as out of range; everything else is unparsed. Letter shares in (b) count in-range letters only.
5. **Letter-share centers.** Design 337 prints "A 30.8, B 30.8, C 22.1, D 16.3%" and also defines them as "the share implied by uniform answering given each item's option count", whose exact values are 30.82/30.82/22.11/16.25. At an attainable edge they disagree (395 A answers of 1,103 = 35.81%: inside the exact band, outside the printed one). Applied: the printed numbers; a BOUNDARY NOTE is printed when the exact rates would decide differently.
6. **Counting strata for non-integers and 0.** Design 328-331 name {1}, {2}, {3-4}, ≥5. Applied: x = 1, x = 2, 3 ≤ x ≤ 4, x ≥ 5; so 3.5 counts in {3-4}, while 0 and non-integers in (1,2), (2,3), (4,5) fall in no stratum (printed as "outside"). A model that answers 0 often is not caught by the {1} band.
7. **Medians with no parsed answer** are undefined and FAIL without a direction (so they never count as a habit shared with the parent).
8. **Row 2 vs row 3 of the outcome table.** Row 2 (design 407): "T3 fails only on statistics where the Stage-2 parent's own R0-dev reading (L3) fails in the same direction: count ≥5 above its band, size median below or <25 cm above its band, letter A above its band". Row 3 (408): "T3 fails on a statistic the parent passes: count {1} or {2} band, ≥5 below its band, out-of-range letters, option text". Applied: the criterion (every failed statistic failed by the parent in the same direction → row 2; otherwise row 3); the listed statistics are read as examples. This matters now: an over-counting habit necessarily pushes {2} and {3-4} below their bands (v1.1: ≥5 at 96.1%, {2} at 2.9%, {3-4} at 0.3%), and row 3 names "{2} band". Under the binding reading, a v1.2 that keeps the parent's over-count would go to row 3 (stop) even when the parent fails {2} the same way; under the applied reading it goes to row 2 (redo Stage-2 LM). The read-out prints the failed statistics that row 2 does not name. Failed statistics the table names nowhere (letter C, {3-4}, size ≥2 m, distance median) follow the criterion. A parent failure in the opposite direction counts as "parent does not share it" (row 3).
9. **Precedence.** Rows 2-5 can hold at once. Applied: row 5 (T4(iii)/(iv) fail) first; then a T3 failure (row 2/3) even if T4(i)/(ii) also fail (row 4 says "while T3 passes"); then row 4; row 1 only when every check passes. While geometry or slot is pending, a row 2/3/4 outcome is printed PROVISIONAL.
10. **Registry rounding.** Design 362 names "the registry's `macro_over_categories`", which rounds each category to 4 decimals before averaging. Applied: the registry numbers for T4(i) and (ii); the unrounded difference is printed with a BOUNDARY NOTE if it would decide differently. The B0 flag uses unrounded item means, as `eval_g3_gate.gate_r0_dev` does.
11. **Geometry boundary arithmetic.** `eval_g3_gate.py`:296 compares raw floats, so a change of exactly 0.005 can fail by float error (0.0050000000000000044). Applied: the design's decimal inequality, with a 1e-12 slack that absorbs float error only. Also added (not thresholds): a reading is INVALID unless it has 53 K1 clips, 100 Hab90 frames in 20 episodes and finite values.
12. **"score drop".** Design 395: "v1.2's score drop under slot shuffling". Applied: the script's `drop_pp`, the item mean (micro) over the 1,000 items of clean minus shuffled score (numeric items score by MRA, fractional), not a macro.
13. **T4(iv) uses `eval_g3_gate.py`, which requires `--dev-twins-jsonl`.** Design 395 says to run the script with `--shuffle-on r0`; it also evaluates every dev_twins item unshuffled. Applied: an empty dev_twins file, so only R0-dev items are read; the script's other sub-gates then FAIL by construction and it exits 1 (expected and checked).
14. **Which B0 reading the flag uses.** Design 400: "micro v1.2 − B0". Applied: the `b0_prefill32` R0-dev arm (the only B0 R0-dev reading), identity `017d6fcd…`.

## 7. Cross-check
Codex `gpt-6.2-astra` (high, read-only sandbox; lane `spatial_v2_v11/gate_v2_codex_read`) read the scripts, the design and the reference outputs twice, while the reference jobs ran (`stage/gate_v2/codex_read/final.md`, `final2.md`). Both passes returned `VERDICT: ISSUES`; every listed defect was fixed:
- Identity binding: the read-out now requires each arm's prediction header to carry its expected sha (candidate: `--candidate-sha`) and `model_source` `bundle` (B0 `hf_baseline`), and counts a geometry or slot verdict only if it names the candidate's and v1.1's bundle shas and has no recorded problems; otherwise INVALID and the outcome stays PENDING. Tested: v1.1's verdicts offered for another sha give INVALID.
- Re-scored rows are aggregated under the manifest's categories; a row whose category differs from the manifest stops the read-out.
- Geometry: INVALID unless 53 K1 clips, 100 Hab90 frames in 20 episodes and finite numeric (not boolean) metrics. Slot: INVALID unless n = 1,000, the pinned subset sha `9c2a88df…`, seed 0, real bundles and finite drops; the parent never gates.
- `gate_verdict.sh` uses a fresh per-invocation directory, exactly one receipts tar per arm, checks every download and extraction, and propagates failures.
- Out-of-range letters are read only from answers that are a single letter (R3); rows 2-4 print PROVISIONAL while geometry or slot is pending; undefined medians carry no direction.
- The dry-run check requires exactly one `TEST_ONLY_RC=0` and one `SQUEUE_RC=0` (it now FAILS on a full `general` queue: `QOSMaxSubmitJobPerUserLimit`).
The second-pass fixes were re-tested here (synthetic edge cases and the real reference files) but not re-read by Codex.
