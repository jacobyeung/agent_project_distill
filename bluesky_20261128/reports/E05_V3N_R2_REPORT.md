# E05 v3n revision 2: data report (lane `spatial_v2_v11/e05_v3n_cov_rows`, L1)

Revision 2 removes the kept E05 v2 rows that the instance-0 defect makes wrong or ambiguous, and leaves every other row of revision 1 (`E05_V3N_REPORT.md`) unchanged. Revision 1 stays on GCS as the fallback. Built 2026-12-01 on trinity-2-28 from the verified state of revision 1. No new verification and no Gemini call were needed. No benchmark or R0 file was opened.

## Result
| Object (`gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/`) | Rows | sha256 |
|---|---:|---|
| `e05_v3n_r2_all_verified.jsonl` | 7,991 | `fdeba5199e9ae49932ecb43c1ed8e77d1841471f5c213f019fe637248e4c656a` |
| `e05_v3n_r2_s2_nodt.jsonl` (minus every row on the 30 dev_twins scenes and the sibling `arkitscenes/47331878`) | 7,289 | `42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792` |

The Stage-3 launcher's dev_twins exclusion leaves **7,289** rows of the main file, so `EXPECT_E05_ROWS=7289`. **T0: PASS, no failure.**

## The defect and the rule
In every K1 ground-truth file the background is −1. GT id 0 is therefore a real object (ARKitScenes and ScanNet captures use it), but the factory's `Scene3DGraph` skipped it. A "unique" referent could share its label with instance 0, and a count could miss it.

**Rule (deterministic, `instance0_audit.py`).** Instance 0 is *present* if it has at least one pixel in any valid anchor frame. A row is *affected* if instance 0 is present and one of these holds:
- **Object rows:** a label that the row grounds (every `locate` query in its trace) equals instance 0's label.
- **multi_instance_disambig, target label:** the referent is "the ⟨a⟩ first visible in frame f", so the row is affected only if instance 0 also first appears in frame f. Its other, singleton label follows the object rule. Where instance 0 first appears in another frame, the referent stays unique and the gap is unchanged, so the row stays.
- **large_set_count_ge5:** the counted category equals instance 0's label.

Camera-motion rows ground no object and are never affected. Instance 0's first-visible frame follows the factory: the first valid frame with at least 0.2% of the image, else the first with at least 80 px, else the first with any pixel.

The new v3n rows were mined with instance 0 included (revision 1, `mine_c24b` and `mine_chiral_b`), so none of them is affected.

## Rows dropped from the kept families (`dropped_instance0_rows.txt`: row id, family, scene, dev_twins flag, reason)
| Family | Outside dev_twins | On dev_twins / sibling | Total |
|---|---:|---:|---:|
| metric_distance | 13 | 2 | 15 |
| relative_size_neighbor_guard | 12 | 2 | 14 |
| chiral_direction_toward | 17 | 2 | 19 |
| chiral_direction_away | 13 | 1 | 14 |
| ego_polar_out_of_view_cam_k | 5 | 0 | 5 |
| multi_instance_disambig | 5 | 0 | 5 |
| camera_motion_forward / camera_motion_reversed | 0 | 0 | 0 |
| **Total** | **65** | **7** | **72** |

No replacement was generated for any dropped row.

The two chiral families were re-drawn with the sampling notice's water-filling rule, over the kept rows that survive outside dev_twins (taken first) plus new chiral rows that revision 1 had already verified. Label balance is exact again, and no family falls short:
- **chiral_direction_toward:** 460 rows, 115 per label. Front is 115 kept. Right is 94 kept + 21 new. Back is 21 kept + 94 new. Left is 80 kept + 35 new.
- **chiral_direction_away:** 447 rows, 112/112/112/111. Front is 24 kept + 88 new. Right is 77 kept + 35 new. Back is 112 kept. Left is 83 kept + 28 new.

The chiral strata use 150 and 151 new rows (revision 1 used 142 and 146). Kept rows outside dev_twins that fall outside the draw: 133 toward and 138 away. Every other new family's selection is byte-identical to revision 1.

## Rows per family (in file / after the launcher's exclusion)
- metric_distance: 1,174 / 1,005
- relative_size_neighbor_guard: 597 / 513
- ego_polar_out_of_view_cam_k: 497 / 420
- multi_instance_disambig: 536 / 488
- camera_motion_forward: 421 / 354
- camera_motion_reversed: 414 / 354
- chiral_direction_toward: 559 / 460
- chiral_direction_away: 545 / 447
- count_natural, object_size_natural and the five mc_* families: 464 / 464 each

## T0 on revision 2, line by line
1. **Rows per family:** as listed above. The file holds 3,248 new-family rows, 301 new chiral rows and 4,442 kept E05 v2 rows.
2. **Letter positions:** 116/116/116/116 in all five lettered families.
3. **Ground-truth recompute:** 7,991 of 7,991 rows agree.
4. **Loader checks:** 7,991 of 7,991 rows pass `verify_e05_v2_capture_join` with `Stage2RoomExclusionGuard` (0 hits, digest `a86f177c…`), `assert_zero_tool_row` and the telemetry regex, and every contact frame has a valid pose.
5. **dev_twins:** 0 new rows on the dev_twins scenes or the sibling. 702 kept rows sit there, verbatim.
6. **Encoding:** every row fits SEQ_LEN=192 with the worst-case frame line and `reject_truncated_answer=True`. The longest row is 170 tokens.
7. **Option texts:** 0 contain f⟨d⟩ or s⟨dd⟩ tokens.
8. **Notice bounds and baselines:**
   - The largest single count value covers 21.6% of count rows (bound 25%): pass.
   - Option-text shares are exactly 25% in every stratified group: pass.
   - Chiral labels in the rows Stage-3 trains on (outside dev_twins): toward 25/25/25/25%, away 25.1/25.1/25.1/24.8%.
   - Best constant answer accuracy: 25% for each lettered family, 21.6% for count, 29.5% and 29.7% for chiral toward and away over the whole file, under 1% for the continuous families, and 7.5% for relative_size_neighbor_guard.
   - Predicting the count from the category word alone (leave-one-out) scores 19.2%.

Full outputs are in `logs/e05_v3n/final_r2/`: `t0_report.json`, `draw_report.json`, `assemble_report.json` and `instance0_audit.json`.

## What the defect means for E05 v2 rows already used elsewhere
Of the 5,476 E05 v2 rows, **127 are affected** under the rule above. Instance 0 is present in 142 of the 213 captures those rows use.

| Family | Affected rows | On the 30 dev_twins scenes or their sibling |
|---|---:|---:|
| large_set_count_ge5 | 55 | 6 |
| chiral_direction_toward | 19 | 2 |
| metric_distance | 15 | 2 |
| chiral_direction_away | 14 | 1 |
| relative_size_neighbor_guard | 14 | 2 |
| ego_polar_out_of_view_cam_k | 5 | 0 |
| multi_instance_disambig | 5 | 0 |
| small_object_size_lt30cm, camera_motion_forward, camera_motion_reversed | 0 | 0 |
| **Total** | **127** | **13** |

So 13 of the affected rows sit on the 30 dev_twins scenes or their same-room sibling. Every model that trained on E05 v2 (the Stage-2 and Stage-3 runs of v1.1) saw these rows.
