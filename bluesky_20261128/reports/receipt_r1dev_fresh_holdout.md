# Receipt: R1-dev fresh holdout (lane spatial_v2_v11/r1dev_fresh_holdout, 2026-12-02)

**R1-dev was declared at 04:05 ET with manifest sha256 `1f2e84595662810ccb2400c0127d75342f3cf4fe384c9ac6c61cc266d7f7c7e3`.** It holds 10,446 questions on 58 ScanNet++ rooms, and no model has been read on it. A new recipe may now train. Status lines are in `logs/r1dev/status.txt`: STARTED 03:38, PLAN 03:44, BUILT, then DECLARED 04:05.

## Plan (`stage/r1dev/PLAN.md`, written 03:44 ET before any item was generated)
- **Scenes.** R1-dev uses the 58 usable ScanNet++ full-GT captures of the R0-rl reserve: 62 are listed, and 4 stay deferred because they failed the registered pose gate.
  - The 2026-11-16 census placed R0 outside every lineage stream, BENCH v2, dev-S1 and withheld-80.
  - R0-dev took the first 100 rooms of the hash order, and R0-rl took the rest.
- **Frames.** The frames are the existing 32-frame PNGs on trinity-1-18 `/scratch/jjyeung/orch_n30/b10_reserve/frames`. All 1,856 referenced frames match the per-scene manifests chained to FRAMES_MANIFEST 450e4125 (`gen/verify_frames_x12.out`).
- **Items.** The items come from R0-dev's own generator, unchanged (`gen_questions.py` r0gen-v2 efc782a0, `r0lib.py` dab625c9). Its only parameter is the per-type cap multiplier, and the split label is `R1-dev`.
  - Flattening uses `aggregate.py`'s one-layout lines.
  - Conversion uses `convert_r0dev.py`'s logic with benchmark `r1_dev`.
  - The duplicate rule was fixed at 03:50 ET, before any output was opened: exact (scene, question, options) repeats are dropped, and items that share a qid but differ in options are suffixed.
- **Size.** The ladder of multipliers 6, 9 and 12 was fixed before generation. The rule takes the smallest multiplier whose projected paired macro half-width is at most 1.5 against both v1.1 and B0. The projection (`power.py`) uses per-family SDs from the v1.2b verdict's paired SEs, which are aggregate figures.

| set | items | half-width vs v1.1 | half-width vs B0 |
|---|---:|---:|---:|
| R0-dev | 2,169 | 2.19 | 2.38 |
| frozen R0-rl x3 | 3,397 | 1.89 | 2.08 |
| x6 | 6,188 | 1.51 | 1.70 |
| x9 | 8,461 | 1.37 | 1.56 |
| **x12 (chosen)** | **10,446** | **1.30** | **1.48** |

## Disjointness evidence (`stage/r1dev/overlap/`)
- **Overlap tool.** `compare_r1.py` is `stage/scene_overlap/compare.py` with `r1_dev` and two more streams added; the diff is in `compare_r1.diff`. For `r1_dev` it finds 0 H1, 0 H2, 0 bare-id cross-dataset and 0 numeric-alias hits.
  - Streams checked: E05 v2, v3n, v3n_r2, v3n_r2_s2_nodt (B1′'s only rows file, 42678fed), K1 train and held-out, the E05 factory pinned list, Stage-1B QMG masks, Hab-MultiFOV (mp3d) and Dyn4D.
  - All 58 scenes lie in R0_ROOMS (bdb5d402).
  - The full output is in `hits_r1.json` and `compare_r1_out.txt`.
- **Substring search** (`substring_check.json`). No R1 scene id appears in any of these files:
  - the six benchmark id files: vsi5130, revsi999, vsti450, dsi, egoexo4d_2ab, dev_twins;
  - R0-dev's ids and R0_DEV_ROOMS (0 shared rooms);
  - the benchmark guard 3119aa4a, dev-S1 969cdb56, WITHHELD_ROOMS_80 634820b4 and K1_SPLIT;
  - the K1 manifest, the Stage-1B split, Hab-MultiFOV, Dyn4D and the DSI map.

  A positive control (a trained E05 id) is found 8 times, so the search does work.
- **LIBERO and navigation.** LIBERO is simulated, and navigation runs on Matterport3D. Neither holds any ScanNet++ scene, and the bare-id check covers accidental id reuse.

## Per-family counts and ground-truth distributions (`stage/r1dev/set/stats.json`, aggregate only)

| Family | Items | Split |
|---|---:|---|
| Counting | 1,212 | 537 single, 675 multiple |
| Object size | 1,085 | |
| Absolute distance | 1,820 | |
| Relative distance | 1,146 | 620 closest, 526 farthest |
| Direction easy | 1,328 | 477 away |
| Direction medium | 1,328 | 517 away |
| Direction hard | 1,328 | 467 away |
| Appearance order | 1,143 | |
| Room size | 58 | one per room |

Items per room: minimum 17, median 194, maximum 228. Next to each R1-dev figure is R0-dev's gold figure from the gate verdict, where one exists.

| Statistic | R1-dev | R0-dev |
|---|---|---|
| Counting share {1} | 0.0% | |
| Counting share {2} | 49.0% | 54.0% |
| Counting share {3-4} | 32.6% | 29.4% |
| Counting share ≥5 | 18.4% | 16.6% |
| Counting outside every stratum | 0% | |
| Letters A/B/C/D, 6,271 lettered items | 32.3 / 31.3 / 22.2 / 14.3% (arity-uniform 32.1 / 32.1 / 21.5 / 14.4) | 32.0 / 30.2 / 22.1 / 15.7% |
| Direction hard: front-left + front-right | 57.1% | 56.3% |
| Direction medium: "back" | 27.7% | 28.9% |
| Object size median | 51 cm | 52 cm |
| Object size < 25 cm | 22.3% | 21.8% |
| Object size ≥ 2 m | 14.2% | 16.0% |
| Absolute distance median | 1.86 m | 2.18 m |
| Room size median | 15.8 m² | |

Checks: 0 multiple-choice gold letters outside the options, 0 unparsable numeric gold, 0 numeric gold appearing as a token in the question, and 1 layout per scene. The evaluator check (`gen/check_manifest_x12.out`) finds 0 gold paths in the model input and media equal to the tar members (1,856).

## Manifest and declaration
- Manifest: `stage/r1dev/MANIFEST.sha256`, sha256 1f2e8459…7c7e3.
- Declaration: `stage/r1dev/DECLARATION.md`, 04:05 ET. Its copy is `/data2/jjyeung/agent_project_data/distill_design/R1DEV_DECLARATION_20261202.md`, and a line was appended to that directory's `INDEX.md`.
- GCS prefix `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_r1dev_v1/` (new):
  - `manifests/r1_dev.jsonl` 0d233c9a;
  - `media/r1_dev_frames.tar` bfa9d3a7 (461 MB, uploaded at 8 MB/s);
  - `code/spatial_v2_code_s3_v11_r1dev.tar.zst` 87ae2da1.

  Each has a `.sha256` sidecar, and the GCS crc32c of each equals the local file's (`stage_gcs/gcs_crc32c.txt`).
- Code tar. It is the R0-dev eval tar b78cf62f with two files swapped. In `eval_7bench_qa.py`, `r1_dev` is added with expected count 10,446. `orchard_eval_qa_launch.sh` gains `GCS_R1DEV_URI` and the `r1_dev` case and staging. The diff is `code/r1dev_vs_r0dev.diff`; `code/compare_vs_r0dev_tar.json` shows that no other member differs.

## Evaluation scripts for the reference arms (dry-run, not submitted): `stage/r1dev/eval_v2/`
- **Derivation.** `gen_r1_eval.py` derives them from the R0-dev scripts. It changes only the set, the code tar and its sha, the run id, the output and live-log prefixes (`eval_r1dev_20261202/…`, `b1prime_v1/eval_r1dev/…`), the job names (`a15_r1_*`, `a15_b1pe_r1*`) and the shard, GPU, CPU, memory and time flags. Any other line change makes it refuse. Each per-script diff is in `*_dry.diff` and `*_submit.diff`.
- **Resources per arm.**

| Arm | GPUs | Memory | Time limit | Estimated read |
|---|---:|---:|---|---|
| B0 prefill-32 | 4 shards | 256G | 2.5 h | ~1.9 h |
| v1.1 (9d0dbf45) | 1 | 256G | 3 h | ~2.2-2.4 h |
| v1.2b (c0cb4050) | 1 | 256G | 3 h | ~2.2-2.4 h |
| B1′, each of 4 readings | 4 shards | 256G | 2.5 h | ~1.9 h |

  The four B1′ readings are lr2e-6 and lr1e-5, each in the primary and secondary protocol. The lr1e-5 scripts keep their `__UNFILLED_EXPORT_SHA256_lr1e-5__` pin and refuse to submit until it is filled.
- **Dry runs.** All seven were run in one Orchard session (`eval_v2/all_dry.sh`, `eval_v2/all_dry.out`), and every one printed `DRYRUN_CHECK PASS`. The final sbatch flags carry each arm's `SBATCH_EXTRA` (the last flag wins), with `BENCHMARKS=r1_dev` and the r1dev code tar. `sbatch --test-only` returned `QOSMaxSubmitJobPerUserLimit` for every arm: this is the user's current per-user submit limit, not a script fault.
- **Commands.**
  - Dry run one arm: `cd /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r1dev/eval_v2 && timeout 120 ssh orchard 'bash -s' < <arm>_dry.sh`
  - Submit one arm: `timeout 120 ssh orchard 'bash -s' < <arm>_submit.sh`
  - `<arm>` is one of `b0_prefill32`, `v11_9d0dbf45`, `v12b_c0cb4050`, `b1p_lr2e-6_primary`, `b1p_lr2e-6_secondary`, `b1p_lr1e-5_primary` or `b1p_lr1e-5_secondary`.
  - Submit only B1′'s chosen pair, as rule §3.2 picks it from the R0-dev readings.
- **Remaining.** The gate readout tooling (`stage/gate_v2/gate_readout_v2_1.py`) is written for `r0_dev`, with R0-dev composition constants and gold bands. An R1 variant needs R1-dev's composition and gold distributions, which are in `set/stats.json` as aggregates. That variant is not built here.

## How R1-dev differs in kind from R0-dev, and what a reviewer could distrust
1. **Fewer rooms, densely sampled.** R1-dev has 58 rooms against R0-dev's 98, with a median of 194 items per room against about 22. The projected half-width uses the gate's item-level bootstrap, so the room-level uncertainty is larger than 1.30 / 1.48. Room size (58 items) holds about half of the projected variance.
2. **A different mix inside some families**, caused by candidate saturation at cap 12, not by any choice:
   - counting is 56% "multiple" (R0-dev 25%);
   - relative distance is 46% "farthest" (R0-dev 33%);
   - the absolute-distance median is 1.86 m (R0-dev gold 2.18 m).

   Habit checks must use R1-dev's own gold bands.
3. **R0-rl's ground-truth histograms were seen before.** They were printed on 2026-11-16 (`R0_QUESTIONS_SUMMARY.json`) and used for R0-dev's no-information constants. That file covers the x3 items, not this set, and no model output was involved.
4. **Inherited limits.** The census's open limits carry over: no T0/CP1 scene lists, recaptures were checked by mesh only for R0-dev, and the base model's pretraining exposure is unknowable. The set is ScanNet++ only.

## Withheld pool
`WITHHELD_ROOMS_80.json` (634820b4) lists 80 rooms (40 ScanNet, 40 ScanNet++), drawn on 2026-11-15 from the sealed step-544 leg's training division. They were held out of the later old-lineage legs (A0/D0/N) as a check on room-size rows. Step 544 (B1 = m544) trained on them, so they are not fresh for every arm read on R0-dev, and R1-dev does not use them. Spatial-V2's streams exclude them.

## Generation provenance
- **Runner.** `stage/r1dev/gen_r1.py` (33191a0d) ran on trinity-1-18, CPU only at nice 10, with 8 workers per multiplier. Each run checks the generator's sha before it starts. All 58 scenes finished with 0 errors at x6, x9 and x12.
- **Raw outputs.** They are in `stage/r1dev/gen/x{6,9,12}/` and on trinity-1-18 in `/scratch/jjyeung/r1dev_gen/`.
- **Inputs.** The generator read only the GT cache on trinity-1-18's local `/scratch`. Trinity NFS IO stayed at small reads of design files plus this receipt. No GPU job was submitted, and no other job was touched.
