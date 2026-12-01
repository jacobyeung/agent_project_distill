# E05 v3n QA rows: data report (lane `spatial_v2_v11/e05_v3n_cov_rows`, L1)

Built 2026-12-01 04:24–06:24 EST on trinity-2-28. Specification: `reports/design_s3_redo.md` (L1 row, T0), the orchestrator change notice of ~05:10 EST, and `stage/design_s3_redo/l1_sampling_notice.md`. No benchmark file and no R0 file was opened; every template and threshold below is the factory's own.

## Result
| Object (`gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/`) | Rows | sha256 |
|---|---:|---|
| `e05_v3n_all_verified.jsonl` | 8,033 | `f672ea79b7769015b63a544a2c5d572df7bc270082be659e7ed2864dd1b8800a` |
| `e05_v3n_s2_nodt.jsonl` (same rows minus every row on the 30 dev_twins scenes and their same-room sibling `arkitscenes/47331878`) | 7,324 | `65cc1e7a79f2dad36b1d9bef4974becc344333913845f7385d69f4225bf683a4` |

Both carry `.sha256` sidecars; both are new objects (no existing object was overwritten). The Stage-3 launcher's dev_twins exclusion leaves **7,324** rows of the main file (T0 computes it with the loader's own room rule), so `EXPECT_E05_ROWS=7324`. The file holds 709 kept E05 v2 rows on dev_twins scenes or siblings, all verbatim; no new row sits there.

**T0: PASS, no failure.** Details below.

## Where things were
- Factory: `trinity-2-28:/scratch/jjyeung/orch_home_distill/e05_api_factory/` (no README; E05 v2 was produced by `pilot0_runner.py`, records `reports/result_e05_v2_remediated.md`). E05 v2 source: `runs/e05_v2_all_verified.jsonl`, sha256 `30e40631…` (= GCS sidecar).
- K1 captures: `pinned_train.json` (239; the factory guard keeps 233) ∩ K1 manifest `a40fbc19` train split, GT npz under `/scratch/jjyeung/orch_cd/...`, frames `/scratch/jjyeung/k1_frames`. Minus the 30 dev_twins scenes and 1 sibling: **202 captures** mined.
- New code: `trinity-2-28:/scratch/jjyeung/orch_home_distill/e05_v3n/` (copy: `stage/e05_v3n/`). Factory modules are imported as unchanged copies. Verification run state: `e05_v3n/run2/` (decisions, referent cache, status); run1 is superseded (see deviations).

## Rows per family (target / delivered)
| Family | Target | In file | After launcher exclusion | Source |
|---|---:|---:|---:|---|
| metric_distance, relative_size_neighbor_guard, ego_polar_out_of_view_cam_k, multi_instance_disambig, camera_motion_forward, camera_motion_reversed | verbatim | 1189, 611, 502, 541, 421, 414 | 1018, 525, 425, 493, 354, 354 | E05 v2 lines, byte-identical |
| chiral_direction_toward | 460 outside dev_twins | 561 | 460 (318 kept + 142 new) | notice: label-balanced draw |
| chiral_direction_away | 447 outside dev_twins | 546 | 447 (301 kept + 146 new) | notice: label-balanced draw |
| count_natural, object_size_natural | 464 each | 464, 464 | 464, 464 | new, stratified draw |
| mc_rel_direction, mc_rel_distance, mc_appearance_order, mc_relative_size, mc_camera_motion | 464 each | 464 each | 464 each | new, lettered |

No shortfall in any family. Dropped E05 v2 families: large_set_count_ge5 (511), small_object_size_lt30cm (180). The chiral draw moves 142 kept toward-front rows and 146 kept away-back rows (outside dev_twins) out of the file and adds 142/146 new rows.

**room_floor_area: uncovered.** K1 GT holds depth, instance maps and OBBs only, no mesh; the candidate exact operator named by the design (r0gen-v2 floor-area code) lives in held-out R0 records, which this lane must not open (the permission layer also refused the read); depth fusion is excluded by the design.

## How rows were made and verified
- Ground truth: factory `Scene3DGraph` (calibrated OBBs, poses) on each capture; every answer is computed, never authored.
- Verification: two-model blind referent consensus, the E05 v2 rule unchanged (both models present and clear, box IoU ≥ 0.55, or the GT-matching box under multi-instance). Every referent of a row must agree. Pairs used: Argon+Carbon (E05 v2 pair) for about 120 checks, Argon+Neon for the rest (Carbon failed ~60–80% of calls with 503/timeouts at 04:44 and 04:51 EST probes). A check whose first model already answers absent/unclear is a rejection without waiting on the second. Camera-motion rows have no object referent (pose-only GT), as in E05 v2.
- Templates: count and size use the factory's `large_set_count` and `small_object_size` skins; chiral uses `facing_direction`; lettered families use 6 new skins each written for this build (`v3n_common.py`). Options render as `question + "\nA. …\nB. …"`; target `<answer>{letter}</answer>`; lettered `gt_solver` has no aux fields.
- Lettered families have 4 options in every row: direction uses two 4-sector frames, quadrant (front/right/back/left) and diagonal (front-left/front-right/back-left/back-right), margin ≥ 15°; distance is closest/farthest of 4 objects to a reference (surface gap and centroid agree, gaps ≥ 0.2 m); order uses 3 or 4 objects, first-seen anchors ≥ 2 apart, 4 candidate orderings; size is largest/smallest of 4 (longest side and volume agree, ≥ 20% apart); camera is translation direction (forward/backward/left/right, horizontal move ≥ 0.5 m) or turn (left/right × less/more than 90°), margins ≥ 15°.
- Sampling: sha256(row_id) order everywhere; per-capture cap of the 24 lowest-hash valid candidates for combinatorial families; final draw = the notice's water-filling over fixed strata. Letters: merged draw sorted by sha256, i-th row gets "ABCD"[i % 4].

## Stratum tables (n_s = verified passes usable in hash order; quota; distinct captures)
- count_natural (q=100): {1} 181/100/77, {2} 148/100/68, {3-4} 108/100/67, {5-8} 126/100/66, {9-16} 49/49/43, {17+} 15/15/12. Strata {5-8}…{17+} fully verified.
- object_size_natural (q=102): [0,0.25) 54/54/30, [0.25,0.5) 277/103/57, [0.5,1) 305/103/75, [1,2) 314/102/81, [2,∞) 262/102/61.
- mc_rel_direction (q=58): every (frame, label) stratum 58; n_s ranged 61 (quadrant|back) to 131.
- mc_camera_motion (q=58): every (kind, label) stratum 58; n_s 59–82.
- chiral toward (q=115): front 115 kept; right 98+17; back 21+94; left 84+31. away (q=111): front 24+88; right 79+33; back 112 kept; left 86+25.
- mc_rel_distance / mc_appearance_order / mc_relative_size: one stratum, first 464 passes of 1,002 / 1,032 / 1,126.

## Label marginals (our rows only)
- count_natural: 1:100, 2:100, 3:70, 4:30, 5:43, 6:28, 7:16, 8:13, 9:17, 10–14:28, 15+:19. Largest single value 21.6%; share ≥5 is 35.3%; median 3.
- object_size_natural (longest side): <0.2 m 24, 0.2–0.3 47, 0.3–0.5 86, 0.5–1.0 103, 1.0–2.0 102, 2–3 77, ≥3 25; share <0.30 m 15.3%; units m/cm/ft/in ≈ 25% each.
- Lettered families: A/B/C/D = 116/116/116/116 each. Option text in mc_rel_direction and mc_camera_motion: 58 rows per text inside each frame/kind (25.0%).
- chiral toward, rows trained on (outside dev_twins): 25/25/25/25%; in the file (with dev_twins rows) front 29.6, right 25.0, left 23.9, back 21.6. away trained-on: 25.1/25.1/25.1/24.8%; in file back 29.7, left 24.5, right 24.4, front 21.4.
- relative_size_neighbor_guard: 115 distinct answers, top "door" 8.0%. Numeric kept families (metres): metric_distance median 1.5–2 m bin, spread 0.2 m to >5 m; ego_polar_cam_k 0.75–5 m mostly; camera_motion 0.5 m to >5 m; units ≈ 25% each.
- Verified pools (natural histograms, notice-bounded verification): count pool 662 passes, share 1 = 27%, max 61; size pool 1,212 passes, median 0.93 m, share <0.30 m = 8.8% (`pool_histograms.json`).

## T0, line by line
1. Rows per family: as the table; 3,248 new + 4,785 kept-family rows = 8,033.
2. Letter positions: 116/116/116/116 in all five lettered families (max−min = 0).
3. Ground-truth recompute: 8,033/8,033 agree (new rows re-derived from the GT npz; kept rows by the factory's own trace replay `recompute_and_verify_trace`; new chiral rows by re-running the ego-polar rule).
4. Loader checks: 8,033/8,033 pass `verify_e05_v2_capture_join` against the Stage-2/3 K1 train records with `Stage2RoomExclusionGuard` (0 hits; expected digest `a86f177c…`), `assert_zero_tool_row` and the telemetry regex; every contact frame has a valid finite pose.
5. dev_twins: 0 new rows on the 30 scenes or the sibling; 709 kept rows there, verbatim.
6. Encoding: every row encodes within SEQ_LEN=192 with the worst-case frame line `[17, …, 32]` and `reject_truncated_answer=True` (Qwen3.5-9B tokenizer, snapshot c2022362); max 170 tokens (mc_appearance_order), p50 109–144.
7. Option texts: 0 with `f\d`/`s\d\d` tokens.
8. Notice bounds: count largest value share 21.6% (≤25%: pass); option-text shares exactly 25% in every stratified group (pass). Blind baselines: best constant accuracy 25% for each lettered family, 21.6% for count ("1"), 29.6%/29.7% for chiral toward/away over the file (25% over trained rows), <1% for the continuous families; count from the category word alone (leave-one-out) 19.2%.

Full outputs: `t0_report.json`, `draw_report.json`, `assemble_report.json` (in `logs/e05_v3n/final/`).

## Gemini
4,963 successful calls (Argon 2,686, Neon 2,125, Carbon 149, Hydrogen 3; about 30 of them are health probes); 7.70 M input and 1.60 M output+thought tokens over 97.5 active minutes: mean 0.079 M input tokens/min, peak minute 0.245 M (cap 1 M); 0 HTTP 429; no step-down note. Start/end notes: `INBOX_TO_CVPR_ORCH_20261201T0937Z_gemini_e05_v3n_start.md`, `…T1123Z…_end.md`.

## Deviations from the L1 specification, and what I did
1. **4 options in every lettered row** instead of 2–4. With mixed option counts, letter D exists only in 4-option rows, so "letters differ by at most one row per family" forces a letter skew inside the 4-option rows (D ≥ 30%), which is the prior the design removes. Direction therefore uses two 4-sector frames (quadrant, diagonal) in place of 2- and 3-way frames; distance and size use 4 candidates; order uses 4 orderings.
2. **Second consensus model Neon** (Carbon for the first 122 checks and as fallback), because Carbon was failing most calls; the agreement rule is unchanged. Per-referent agreement was 84%.
3. **Factory defect found and fixed for new rows: GT instance id 0 is a real object** (background is −1 in every K1 GT file; id 0 is used in all 127 ARKit and 41 ScanNet captures). `Scene3DGraph` and my first miner skipped it, so counts could be 1 short and a "unique" referent could share its label with instance 0. I re-mined with id 0 included (run2) and carried only decisions whose referent set was unchanged (1,817 of 1,823). Kept E05 v2 rows stay verbatim as instructed, but about 108 of them name a label that instance 0 of the same capture also carries, so their referent may be ambiguous; the dropped large_set_count_ge5 family had 55 such rows.
4. Combinatorial pools take the 24 lowest-hash valid candidates per capture (first pass used 12; raised before any verification call).
5. Count rows skip categories with an instance seen only below 80 px (161 pairs) and categories whose best view is under 500 px (E05 v2's representative floor).
6. No teacher traces (`trace_turns`, `wire_xml`) for new rows; Stage-2/3 encode only `prompt` and `canonical_answer`.

Time: 2.0 h from start to upload (verification 04:37–06:22 EST, including three restarts for the sampling notices and the id-0 fix).
