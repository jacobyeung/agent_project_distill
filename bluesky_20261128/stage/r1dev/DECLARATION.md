# R1-dev declaration

Declared 2026-12-02 04:05 ET (09:05Z) by lane spatial_v2_v11/r1dev_fresh_holdout, before any new Spatial-V2 recipe trains.

**Manifest:** `stage/r1dev/MANIFEST.sha256`, sha256 `1f2e84595662810ccb2400c0127d75342f3cf4fe384c9ac6c61cc266d7f7c7e3` (32 lines). Key entries: eval manifest `r1_dev.jsonl` 0d233c9adfc50a0da1f8c387076ba65b8ec2f406af041dc312b9beabd418543f; frames tar `r1_dev_frames.tar` bfa9d3a7bedd84ffb471207b189bfc06a1f3a357165a675d0185d0c7687e0344; eval code tar `spatial_v2_code_s3_v11_r1dev.tar.zst` 87ae2da141e9730d9505d8f6168d8eecd6f2def5427ed7f2ce0a5d0dfb8b8929; evaluator item-set hash 62322fdf2e6938be7089573a0921fbd6bb5e8d8423a1b7c4dfb3cffb0808a3dd. Staged at `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_r1dev_v1/{manifests,media,code}/` with `.sha256` sidecars (crc32c of every object equals the local file's).

## What R1-dev is

10,446 questions on 58 ScanNet++ rooms: the usable full-ground-truth captures of the R0-rl reserve (R0_SCENES.json f7c45817; four captures stay deferred on the registered pose gate). The questions come from the generator that built R0-dev (`gen_questions.py` r0gen-v2 efc782a0, `r0lib.py` dab625c9, unchanged) at per-type cap multiplier 12, chosen by the pre-registered size ladder in `PLAN.md` (6 / 9 / 12; the smallest whose projected paired macro half-width is at most 1.5 against both v1.1 and B0: 1.30 and 1.48). Same nine categories, wording, answer formats, 32-frame layout and evaluator protocol as R0-dev; ground truth is the generator's own frame-tied annotation. 21 exact duplicates were dropped and 67 shared qids suffixed, as `PLAN.md` fixed before any file was opened.

Disjointness: 0 exact, 0 same-room, 0 bare-id and 0 numeric-alias hits against every Stage-1B/2/3 training stream and B1′'s rows file (`overlap/hits_r1.json`); 0 substring hits of any R1 scene id in the six benchmark id files, R0-dev rooms, the benchmark guard, dev-S1, withheld-80, K1 and the Hab/Dyn4D manifests, with a positive control (`overlap/substring_check.json`); all 58 lie in R0_ROOMS.

**No model has been read on R1-dev** or on any R0-rl item: the R0-rl RL kit was never run, and no file of this campaign names R0-rl. Nothing in R1-dev was chosen with a model's output in view; the only model-derived input was the aggregate per-family SE table of the v1.2b gate verdict, used to choose the size.

## Rule of use (fixed by the orchestrator)

1. Each arm is read on R1-dev once per protocol.
2. The reference arms (B0, B1′'s chosen (arm, protocol) pair, v1.2b, v1.1) may be read at any time.
3. A new recipe is read on R1-dev only after its training has finished and its design file predates the read.
4. Per-item ground truth is opened by nobody until the orchestrator rules R1-dev spent. Aggregate statistics computed from ground truth (`set/stats.json`) and per-family scores are not per-item ground truth.
5. R0-dev stays a development set for diagnosis and for choosing among fixes; the gate for any new recipe is R1-dev.

## Known limits

58 rooms (R0-dev: 98) at a median of 194 items per room: the item-level half-width understates room-level uncertainty. Room size has 58 items and holds about half the projected variance. Inside counting, 56% of items are "multiple" counting (R0-dev 25%), because the single-category candidates saturate at the higher cap; relative-distance "farthest" is 46% (R0-dev 33%). ScanNet++ only, as R0-dev.
