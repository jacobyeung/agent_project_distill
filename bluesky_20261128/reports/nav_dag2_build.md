# DAG2 built ahead: the second on-policy round's collection, runs, traces and reading rule

Lane `spatial_v2_v11/nav_dag2_build`, trinity-2-18, 2026-12-03 23:50 to 2026-12-04 00:31 EST. Relative paths resolve under
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Events: `logs/nav_dag2/status.txt`. No evaluation-split file was read;
nothing was derived from the 84 development episodes beyond aggregates the records already print.

## Question
If NOP reads DROP (the on-policy half carries the reach gain), can DAG2 (a second on-policy round collected by X2's own
policy, `reports/nav_next_arm_p1.md` section 3) train the moment NOP reads out, about 24 hours from now?

## Answer
- **The collection runs now.** Three single-GPU parts on `general` (slices 0:50, 50:100, 100:150 of the first round's 150
  `train_onpolicy_v5` episodes), collected by X2 seed 17's `final_bundle` (`bundle_sha256 47f055e9...`, job 178970), each
  `--time=00:49:00` (1.3 x 37.4 min, the longest first-round part) and `--nice=50`: about 1.9 GPU-hours. A detached feeder
  (pid 2954171) submits a part only when our general jobs number two or fewer (three were queued at 00:29 EST), watches it,
  re-runs an infrastructure failure once and proves the set at the end (`COLLECT_DONE`, `COLLECT_CHECK`).
- **Everything after the collection is built and dry-run, nothing submitted:** three training runs (seeds 17-19, 2.9
  block-hours), nine traces, two trace packs (0.8 block-hours) plus one single-GPU trace, the trace feeder, the death
  watches and the read-out finisher. Commands in order: the `READY 0/7`-`7/7` lines of the status file.
- **The reading rule is fixed** (`stage/nav_dag2/dag2_reading_rule_v1.txt` `bccd67e1...` + `v2` `05295b56...`): P1
  unchanged on osr_exec (3 vs the 4 reference runs as `REFERENCE_4RUNS` prints them, pooled t df 5, harm gate, OWN_TEST);
  UNRESOLVED, the expected word at power 0.15-0.20, makes one 6-vs-6 EXPLORATORY read mandatory (4.9 block-hours + 6.0
  trace-hours, or 2.9 + 3.6 if reference seeds 21-22 exist), and nothing is adopted from it.
- **Spread:** the records support no training-side change that cuts the run-to-run spread (section 5).

## Evidence
- **Collector = the first round's.** Template: `logs/nav_v5/nav5_collect_s2_general_v5c_p4/env.sh` (job 178645, COMPLETE). The
  generated scripts differ from it only in tar v5c -> v5d (one constant: parity move-agreement 0.97 -> 0.92, the bar
  every X2 trace runs at; `stage/nav_v5/nav_v5d_vs_v5c.diff`), the bundle, the slice, names/prefixes, `--time` and
  `--nice` (`logs/nav_dag2/collect/dag2_collect_s*/provenance.txt` holds the diff against the template and against each
  slice's own first-round script). The inference path equals X2's traces' (v5t2): `nav_policy.py` is identical, the
  evaluator differs only in blank-frame and collection hardening. Dry runs PASS x3 (reversal to the template byte for byte,
  `sbatch --test-only`, tar bytes, empty prefixes, run summary of X2 seed 17).
- **Scope:** `verify_dag2_collection.py scope` on the collector's manifests: 150 ids, 45 scenes, 0 of the 84 train_cal_dev
  ids, 0 of their 5 scenes (`logs/nav_dag2/tests/scope_v5d.txt`). The collector refuses any other split, scene or id itself.
- **The proof works:** on the first round's three shards as stand-ins the verifier reproduces that round's receipt exactly
  (22387 states; labels stop/forward/left/right 178/2068/11295/8846 = X2's run summary; 452 STOP targets; 6909 blocked
  forwards) and the feeder's finisher computes X4's three v5 pins (`logs/nav_dag2/tests/`). With the wrong expected bundle
  it fails on every part.
- **Checkpoint binding:** a `final_bundle` has no READY marker, so the job checks bytes; the generation and crc32c of all
  seven bundle objects were recorded before submission (`logs/nav_dag2/collect/bundle_objects_pre.txt`) and are re-read
  at the end; the job log must stage exactly that URI with 18859982145 bytes.
- **Training path:** `nav_e2e_code_v6comb2` (X4's tested two-set path) differs from X2's `v6_histfix` only in the second-set
  code, a geodesic check and staging hardening (`nav_policy.py` identical); without set B its draws equal X2's (X4 receipt
  A.4). The run env is seed 19's with tar, `ONPOLICY_BATCH_FRAC 0.25`, the B set at 0.25 and six DONE pins; the dry run
  reverses it to seed 19's and seed 20's env byte for byte. The real v6comb2 staging block refuses the v5 set offered twice
  and placeholder pins, and stages the X2 form unchanged (`launcher_block_negative.txt`).
- **Trace and read-out tooling:** derived from the NOP build by one substitution list (`stage/nav_dag2/derive_from_nop.py`)
  plus hand edits to the comparer (the DAG2 on-policy block), the reader (rule pins, follow-up texts, seed slicing) and the
  finisher (missing retraction list); diffs `stage/nav_dag2/*.diff`. Tests on seed 19's real outputs: watchers 6/6,
  finisher 9/9, reader 13/13 + 10/10, decisions 14/14, comparer 28/28.

## Rejected options
| option | why not |
|---|---|
| v5c tar (literally round 1's code for two parts) | the record names v5d; at 0.97 an X2-policy part could fail parity deterministically, and an unchanged re-run would fail again; no collected value depends on the bar |
| `--time=00:55:00` as round 1 | the brief sets 1.3 x expected; 49 min leaves 11 min over the longest measured part |
| a new collector tar that hashes the staged weights | changes the collection code; object generation + crc32c + bytes bind the checkpoint without it |
| tracing the DAG2 runs on step-250 snapshots or pairing seeds | P1 reads final bundles, unpaired, as the reference |

## 5. Run-to-run spread (no build)
The records support no training-side change that cuts the spread (71% of osr_exec's run variance is shared across a run's
episodes). The one measured candidate, a weight soup of X2 and X2b, read SOUP_NEUTRAL (osr_exec 41 between its parents' 45
and 39; a CPU merge plus 1.2 single-GPU trace-hours; one neutral soup supports no claim). Averaging two checkpoints of a run
was not adopted: steps 250 and 300 correlate r(own) 0.74 and 0.65, so they share the run-level shift. Shared sampler draws
(X2 vs X5) disagree on 17 own-rule episodes against 26 for X2 vs X2b (median 22), one pair: a pairing aid, not a spread cut.

## Risks
- **Power:** DAG2's planned +3 to +9 sits far below P1's 15.4-18.9 detectable size; UNRESOLVED is the expected first word.
- **One collected set:** the three runs vary the training seed on one collection by one policy (seed 17); the read speaks
  for this set, not for collection-to-collection variation.
- **Queue:** general runs one job per user; three jobs of other lanes were ahead at 00:29 EST, so the set lands in the early
  morning of 12-04 at the queue's pace (estimate), well before NOP's read-out.
- **v5d vs round 1's part s1 (v5 tar):** v5d ends an episode on an all-black frame (round 1's s0/s2 did, s1 saw none).

## The decisive test
After `COLLECT_CHECK OK` and `ARM_READOUT NOP DROP (worse)`: rebuild the three runs with the pins, `dry_dag2_job.sh` must
print `DAG2_DRY PASS` (pins = fetched DONE.json; the v6comb2 staging block accepts the real shards), then `READY 3/7`-`7/7`.
The result is one `ARM_READOUT DAG2 <ADOPT|DROP|UNRESOLVED>` line.

## Cross-check (Gemini 4 Neon, read-only; `stage/nav_dag2/neon_read/final_v1.md`): VERDICT ISSUES
No path found for an evaluation or development episode into the set; no collection difference beyond the policy that
changes a state or label except v5d's blank-frame end against part s1's v5 tar. Main objection: pins could be written
before the check passed, and the rule left failures, the trigger and the exploratory read open. All fixed before any job:
feeder v2 (pins only after `COLLECT_CHECK OK`, all seven bundle objects, stop on a failed part), verifier v2, builder gate,
rule v2. Kept: v5d's 0.92 bar and the 49-minute limit (reasons above).

## Status
Collection feeder armed and tested (pid 2954171), nothing of ours queued yet at 00:31 EST; runs, traces, packs, watches and
reader built and dry-run; rule v1 + v2 fixed. Copy: `/data2/jjyeung/agent_project_data/distill_design/NAV_DAG2_BUILD_20261204.md`.
