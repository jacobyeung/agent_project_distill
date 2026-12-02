# R1-dev plan (lane spatial_v2_v11/r1dev_fresh_holdout)

Written 2026-12-02 03:44 ET on trinity-2-18, before any R1-dev item is generated. No model output on R0-dev, on a benchmark or on any R0-rl item was read to write it; the only model-derived inputs are the per-family paired SEs printed in the v1.2b gate verdict (aggregate, used for sizing only).

## 1. Source of scenes and frames

- **Scenes: the 58 usable ScanNet++ full-GT captures of R0-rl** (62 listed in `R0_SCENES.json` f7c45817 with `r0_split=R0-rl, gt_level=full, dataset=scannetpp`; 4 stay deferred on the registered pose gate: 120acffd90, 46001f434d, ab4f373966, cc0aa81452, `DEFERRED.json` cb765f42). R0 is the reserve the 2026-11-16 census built outside every lineage stream (T0, CP1, LEG-S1, D0, division A3, kit07), BENCH v2, dev-S1 and the withheld-80 rooms; R0-dev took the first 100 ScanNet++ full-GT rooms by sha256('R0 split v1 ' + room), R0-rl the rest. R0-rl was registered for RL prompts only; the RL kit that would have used it (RL_KIT_B09) was built and never run, and no workspace file of this campaign names R0-rl (search of reports/, stage/ minus the two diag folders, logs/, briefs/, scripts/: 0 hits).
- **Frames: the existing 32-frame layout** (`floor(linspace(0, total-1, 32))` of iphone rgb.mkv, PyAV 15.1.0, bicubic 640x480 PNG), already decoded on trinity-1-18 `/scratch/jjyeung/orch_n30/b10_reserve/frames/scannetpp/<scene>/`, each PNG checked against `FRAMES_MANIFEST.json` (450e4125) before packing. Fallback: the governed archive `/data3/jjyeung/n30_b10_reserve/R0_RESERVE_20261116.tar` (3.8 GB read, under the 30 GB limit).
- **Not used: the withheld-80 rooms** (`WITHHELD_ROOMS_80.json` 634820b4: 40 ScanNet + 40 ScanNet++ rooms drawn on 2026-11-15 from the sealed step-544 leg's training division as a held-out room check for the A0/D0/N legs). The step-544 leg (B1 = m544) trained on those rooms, so they are not fresh for every arm read on R0-dev.

## 2. Disjointness proof (kept under `stage/r1dev/overlap/`)

A copy of `stage/scene_overlap/compare.py` (identifiers only) with `r1_dev` added as a benchmark, run against every training stream the tool already enumerates: E05 v2 (Stage-2 and v1.1 Stage-3 QA), E05 v3n / v3n_r2 / v3n_r2_s2_nodt (v1.2/v1.2b Stage-3 and **B1′'s only rows file**, sha 42678fed), K1 train and K1 held-out (Stage-1B/2/3 geometry), the E05 factory pinned train list, Stage-1B QMG masks, Hab-MultiFOV (mp3d), Dyn4D (ego4d/argoverse2). Pass criterion: 0 H1 (exact id), 0 H2 (same physical room under a different id), 0 bare-id cross-dataset and 0 numeric-alias hits for `r1_dev`. Separately: R1 scenes ∩ R0-dev rooms = ∅; R1 scenes ⊂ R0_ROOMS (bdb5d402) and ∉ the benchmark guard (3119aa4a), dev-S1 (969cdb56), withheld-80 (634820b4); R1 scene ids absent from the six benchmark id files (`vsi5130`, `revsi999`, `vsti450`, `dsi`, `egoexo4d_2ab`, `dev_twins`). LIBERO (simulated tabletop) and navigation (R2R-CE on Matterport3D; Hab-MultiFOV mp3d) hold no ScanNet++ scene by namespace; the bare-id check covers any accidental id reuse.

## 3. Families and generator

Generator `gen_questions.py` r0gen-v2 (efc782a0) with `r0lib.py` (dab625c9), unchanged, on the cached GT (`data_cache/scannetpp/<scene>`, trinity-1-18 /scratch, no NFS read): the nine R0-dev categories (counting single+multiple, object size cm, absolute distance m, relative distance closest/farthest, relative direction easy/medium/hard toward/away, appearance order, room size m², one per room), D0 v5 wording, raw ScanNet++ labels, frame-tied answers from the 32-frame layout. The only parameter is the generator's `CAP_MULT` (per-type caps; R0-dev used 1, R0-rl used 3); split label `R1-dev`. Conversion: a copy of `convert_r0dev.py` with `benchmark=r1_dev`, qid prefix `r1_dev:`, gold only in `gold`, generator `gt` dropped. Evaluation at the R0-dev protocol (16 of the 32 frames at 320, greedy, the same evaluator). No wording, family weight or answer distribution is chosen or edited; every item the generator emits for these scenes is kept. Flattening to the 32-frame layout copies `aggregate.py` (257f2c33) lines for one layout (`answer = answer_f32`, `frame_indices = frame_indices_f32`, `num_frames = 32`), because `aggregate.py` itself writes only the R0-dev/R0-rl split names. Duplicates (amendment 03:50 ET, before any generated file was opened): an item whose scene, question and option list equal an earlier item's is dropped; items that share a qid but differ in options are kept with an occurrence suffix, as R0-dev did.

## 4. Size (pre-registered ladder, decided on item counts only)

Projected 95% half-width of a paired macro difference (`stage/r1dev/power.py`: per-family SDs from the v1.2b verdict's paired SEs, item-level bootstrap as the gate uses): R0-dev 2.19 (vs v1.1) / 2.38 (vs B0); the frozen R0-rl x3 file (3,397 items) 1.89 / 2.08. Room size is capped at 58 items (one per room) and alone holds a floor of about 0.94 / 1.04. The target ≤ 1.5 needs about 3x the non-room items of the x3 file. Ladder: generate at `CAP_MULT` 6, 9 and 12 (each run complete; the R0-rl x3 file stays untouched); R1-dev = the smallest multiplier whose projection is ≤ 1.5 against both v1.1 and B0; if none reaches it, the largest that the evaluation budget below allows, with the shortfall reported. The chosen file and its multiplier are fixed in the declaration.

Evaluation budget: B0 prefill-32 reads at 1.6-2.1 s/item, v1.1 at about 0.65 s/item. A set above about 4,800 items is sharded (`NUM_SHARDS`) so that each 1-GPU job stays under 3 h.

## 5. Answer-distribution statistics (ground truth only, aggregate)

Per family: counts of items; counting shares {1}, {2}, {3-4}, ≥5 and outside every stratum; letter shares A-D over lettered items and the arity-uniform expectation; hard front-left+front-right share, medium 'back' share; object size median and shares < 25 cm and ≥ 2 m; absolute distance median; room size median; away/toward and closest/farthest splits. Computed by script; no item is printed.

## 6. Staging, manifest and declaration

Frames tar `r1_dev_frames.tar` (`r1_dev_frames/scannetpp/<scene>/<frame:06d>.png`, 58 x 32 PNGs, ~0.5 GB) and `manifests/r1_dev.jsonl` with `.sha256` sidecars to the new prefix `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_r1dev_v1/`; eval code tar = the R0-dev eval tar plus `r1_dev` lines (new object under the same new prefix). `stage/r1dev/MANIFEST.sha256` lists every file's sha256; its own sha256 goes into the `DECLARED` line. Copies kept on /scratch until archived (small).

## 7. Timing

Generation (x6/x9/x12 in parallel on trinity-1-18 CPU, nice 10): about 30-60 min. Checks, conversion, frames, upload, code tar, manifest: about 1.5 h. **Declaration ETA 07:30 ET (latest 08:30 ET).** If the generator saturates or fails, R1-dev falls back to the frozen R0-rl x3 file (3,397 items, sha 5c4034f9, projected 1.89 / 2.08) and is declared on that file at the same ETA.

## 8. Known limits

58 rooms against R0-dev's 98: the item-level half-width understates scene-level uncertainty, more so as items per room grow. ScanNet++ only (as R0-dev). R0-rl's aggregate GT histograms were printed on 2026-11-16 (`R0_QUESTIONS_SUMMARY.json`) and used for R0-dev no-information constants; no model was read on R0-rl. The census's open limits carry over (no T0/CP1 scene lists; ScanNet++ recaptures settled by mesh scan only for R0-dev; base-model pretraining exposure unknowable).
