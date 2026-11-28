# E05 v2 Shard-1 Audit (`500` Traces / `440` Boxes) & Shard-2 (`2,500`-Row Scale) Launch Report

**Date:** `2026-11-28` (`trinity-2-28`, local `/scratch` only — `0` `/data2` NFS writes, `0` File API bytes, `0` deletions, `0` git ops)

## 1. Executive Summary & Verdicts

| Workstream | Verdict | Key Verified Receipts |
|---|---|---|
| **`E05 v2` Shard-2 (`v2_s2`, `target=2,500`)** | **RUNNING / HEALTHY** | Detached `PID=54413` (`setsid`, `seed=2026112803`, `workers=28`, `--exclude-prompts-jsonl v2_s1`), `6,259` strictly unique candidates (`0` overlap with `v2_s1`). Verified live at **`125 / 2,500` traces + `107` boxes** across `19` clean rooms (`11.12 rows/min`, ETA ~3.6 h), **`5.59%` timeout rate (`<10%`)**, **`0` HTTP `429`**, `0.0517 MB/s`, `0` File API bytes, `0` `/data2` writes. |
| **`v2_s1` Trace Stream (`500` rows, `200`-row stratified audit)** | **PASS** | `0/500` exclusion hits (`11/11` canaries), `0/500` privileged `<tool_obs>`/`<tool_response>` fields, `500/500` (`100%`) math recompute + `wire_xml` + extent parity, `0/500` unqueried `UNSEEN` fabrications (after fixing a `0.0 or 1.0` truthiness bug in `verify_v2.py:101`), `0/500` `LOW_PARALLAX` AND-gate failures, `0/500` boilerplate hits. Stratified `200`-row audit: **`200/200` (`100.0%`, `>=97%` bar)** exact symbolic referent & 3D answer; **`190/200` (`95.0%`)** also have every grounded operand box at `gt_iou >= 0.30` (the remaining `10` rows trace to 4 specific GT raster/label discrepancies verified visually). |
| **`v2_s1` Ownhead Box Export (`440` boxes vs Astra 6.2 bar)** | **FAIL ON RAW `p10` MICRO-GT IoU (`0.4246 < 0.70`) — REMEDIATION IDENTIFIED** | Accepted `Argon ∩ Carbon` agreement is tight (`mean 0.9532`, `p10 0.9031`; `<1%` micro `p10 0.9128`), and visual inspection confirms `16/16` worst `<1%` boxes hit the true visual object. However, against raw 2D raster GT bboxes (`inst_map`), **`p10 GT_IoU = 0.4246`** on `<1%` GT mask area (`n=31`; `mean 0.6892`, `median 0.7286`) and **`0.6003`** overall (`N=440`, `mean 0.8220`, `median 0.8811`). Root causes: 8–20 px ScanNet++ mesh-to-RGB raster projection shift on tiny objects, unannotated duplicate instances, inverted-U `door frame` partial-jamb boxes, and ARKitScenes sink+vanity GT conventions. **Do not supervise OWNHEAD with raw rectangle fill; seed offline SAM 3 masks from `consensus_box_1000` and filter `door frame` / `gt_iou < 0.50` for GT-paired box training.** |

---

## 2. `E05 v2` Shard-2 (`v2_s2`, `2,500` Rows) Live Launch Receipts

### 2.1 Candidate Dry-Check & Prompt Deduplication
- Dry-check of `mine_candidate_specs(target_rows=2500 -> pool_size=6282, seed=2026112803)` across `233` clean train captures yielded **`6,282` candidates** across `228` unique scenes (`19` exact `(scene, prompt)` overlaps with `v2_s1`, `4` internal duplicates).
- Added backward-compatible `--exclude-prompts-jsonl` deduplication to `/scratch/jjyeung/orch_home_distill/e05_api_factory/pilot0_runner.py` (`12/12` `pytest` tests pass in `44.40 s`), yielding **`6,259` strictly unique clean candidates** (`>= 3,500` bar; at `v2_s1`'s `60.3%` acceptance rate, expected yield is ~`3,775` rows, comfortably exceeding `2,500`).

### 2.2 Detached Launch & Live Health (`125 / 2,500` Checkpoint)
- **Host / PID**: `trinity-2-28`, **`PID=54413`** (`PPID=1`, `SID=54413`, saved in `/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s2/pid.txt`).
- **Artifacts**: `/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s2/{v2_s2_traces.jsonl,v2_s2_boxes.jsonl,v2_s2_summary.json,stdout.log,pid.txt}`.
- **Live Telemetry (`11m20s` elapsed, `wall_seconds=674.58 s`)**:
  - **Streamed Output**: **`125 / 2,500` verified traces** + **`107` exported boxes** across `19` clean rooms (`scannet` `53`, `scannetpp` `58`, `arkitscenes` `14`; all `10` task families & all `8` epistemic modes active).
  - **Prompt Uniqueness**: `125/125` unique within `v2_s2`; **`0` exact `(scene, prompt)` overlap with `v2_s1` (`500/500`)**.
  - **Exclusion & Math Integrity**: `11/11` canaries (`manifest_sha256=a86f177cc34fa9eea0eab2de80a4b80dea719fa55d8c79ef2f1da8dea71e111b`), `0/125` exclusion hits, `100%` math recompute parity, `84.25%` (`107/127`) Argon-Carbon visual agreement (`mean AC_IoU=0.9448`).
  - **API & Bandwidth Hygiene**: **`11.12 rows/min`** (`16,010 rows/24h` projected at `C=28`), **`timeout_rate = 5.59%`** (`30/537`, `<10%` bar), **`http_429 = 0`**, `http_503 = 50` (`rate_429_503 = 9.31%`), `internet_mb_per_s = 0.0517 MB/s` (`0.17%` of 30 MB/s cap), `file_api_bytes_uploaded = 0`, `0` `/data2` writes (local usage log: `/scratch/jjyeung/orch_home_distill/e05_api_factory/usage.trinity-2-28.jsonl`, `689 KB`).

---

## 3. Full Independent Verification of `v2_s1` (`500` Traces / `440` Boxes)

Executed both `/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s1/verify_v2.py` (`verify_v2_full500_report.json`) and our independent verifier `/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s1/audit_v2_s1_200.py` (`audit_v2_s1_200_report.json`).

| Invariant / Metric | `v2_s1` Full (`N = 500` Traces / `440` Boxes) | Status |
|---|---|---|
| Exclusion Canaries & Split Leaks | `11/11` canaries (`a86f177c...`); `0/500` trace leaks, `0/440` box leaks | **PASS** |
| Unique Clean Scenes / Rooms | `71` scenes / `70` rooms (traces); `83` rooms (boxes) | **PASS** |
| Deterministic Math Recompute / `wire_xml` / Extent Parity | `500/500` (`100%`) / `500/500` (`100%`) / `500/500` (`100%`) | **PASS** |
| Extent Calibration Breakdown | `scannetpp:half_corrected_2x` (`239`), `arkitscenes:full` (`128`), `scannet:full` (`97`), `scannet:half_corrected_2x` (`36`) | **PASS** |
| Privileged Fields in `<tool_obs>` / `<tool_response>` | `0/500` (`0` RGB GT leaks, `0` `best_cand_f`, `0` `wide_cand_f`, `0` `gt_box_1000`/`instance_id`) | **PASS** |
| Real OOF `UNSEEN` Verification | **`0/500` real fabrications** (`17/17` `UNSEEN` rows have `oof_queried=True` and `oof_max_joint_score in [0.0, 0.2525]`; `box_hint` GT IoU range `0.4054–0.9369`, median `0.8834`). *Verifier bug note:* `verify_v2.py:101` used `(oof_max_joint_score or 1.0) >= 0.30`, falsely flagging `7` true `oof_score == 0.0` misses (`file folder` in `1a8e0d78c0` and `4a1a3a7dc5`). | **PASS** |
| `LOW_PARALLAX` AND-Gate / Metric Diversity | `0/43` AND-gate failures; `378` distinct `reproj_m` values, `65` distinct `pose_cond_deg` values | **PASS** |
| `vis_f` / BEV Echo / Count Truncation / Boilerplate | `0` missing `best_t`, `0` redundant BEV, `0` count truncations, `0` boilerplate hits (`114` caught live) | **PASS** |
| `multi_instance_disambig` Slot Index Distribution | `{0: 16, 1: 19, 2: 7, 3: 3}` (non-degenerate randomization; `45/45` match prompt `first_t`) | **PASS** |
| `<think>` Length & Premature Slot / Frame Hygiene | Words: mean `63.85`, median `64`, p90 `84`, max `101` (`<= 220`); `0/500` premature slot IDs; `0/500` hallucinated frames | **PASS** |
| Trace & Box `Argon ∩ Carbon` IoU | Traces: mean `0.9512`, med `0.9758`, p10 `0.8834`; Boxes: mean `0.9532`, med `0.9798`, p10 `0.9031` (`437` `argon_carbon_avg`, `2` `carbon_gt_selected`, `1` `argon_gt_selected`, `0` disjoint averages) | **PASS** |
| Throughput & API Hygiene (`v2_s1_summary.json`) | `9.73 rows/min`, `timeout_rate=7.74%` (`160/2066`), `http_429=0`, `0.0428 MB/s`, `0` File API bytes | **PASS** |

---

## 4. Independent `200`-Row Stratified Audit (`seed=2026112899`)

Proportional stratified draw covering every non-empty `(dataset, task_family, epistemic_mode)` stratum in `v2_s1`:
- **Datasets**: `scannetpp` `94`, `arkitscenes` `54`, `scannet` `52`.
- **Task Families**: `metric_distance` `42`, `large_set_count_ge5` `23`, `chiral_direction_toward` `19`, `chiral_direction_away` `19`, `relative_size_neighbor_guard` `19`, `multi_instance_disambig` `18`, `ego_polar_out_of_view_cam_k` `18`, `small_object_size_lt30cm` `15`, `camera_motion_forward` `14`, `camera_motion_reversed` `13`.
- **Epistemic Modes**: `CLEAN_1PASS` `65`, `CHIRAL_180_TWIN` `38`, `MULTI_SLOT_DEDUP_COUNT` `23`, `LOW_PARALLAX_WIDE_BASELINE` `18`, `MULTI_SLOT_DISAMBIG` `18`, `OUT_OF_VIEW_PERSISTENT_3D` `18`, `TEMPORAL_REVERSAL_INVARIANCE` `13`, `UNSEEN_BOX_HINT_RECOVERY` `7`.

### Stratified Audit Findings (`N = 200`)
- **Split hits / Privileged fields**: **`0 / 200`** split hits; **`0 / 200`** privileged `<tool_obs>` or `<tool_response>` fields.
- **Symbolic referent & exact 3D answer accuracy**: **`200 / 200` (`100.0%`, passes `>=97%` bar)** — every prompt operand resolves cleanly in `Scene3DGraph`, every `multi_instance_disambig` binds the exact `first_t` slot requested by the prompt, every `UNSEEN` `box_hint` hits the true object (`gt_iou` `0.4054–0.9369`), and every `<answer>` matches independent 3D recomputation and `wire_xml`.
- **Visual-box alignment cross-check on trace operands**: **`190 / 200` (`95.0%`)** have every grounded operand's consensus box at `gt_iou >= 0.30` (`0 / 200` have `gt_iou == 0.0`; across all `500` traces, `473 / 500 = 94.6%` have all operands at `gt_iou >= 0.30`, and `10 / 500 = 2.0%` touch one of the `4` `gt_iou == 0.0` boxes). The `10 / 200` flagged rows come from just `5` objects (`arkitscenes/42897668` `sink` `gt=0.1439` [4 rows], `scannet/scene0232_02` `doorframe` `gt=0.2351` [2 rows], `scannetpp/7543973e1a` `cord duct support` `gt=0.0888` [2 rows], `scannetpp/2a496183e1` `fan` `gt=0.2496` [1 row], `scannetpp/469f112e38` `door frame` `gt=0.2510` [1 row]) — all visually inspected in Section 6 below.
- **Qualitative spot-check (8 epistemic modes)**: `<think>` steps accurately cite scene-specific frames, slots, and returned tool values with zero pre-tool metric guessing; one minor stylistic nit observed in `e05_v2_00009` Turn 1 (`"Initial parameters validated for kitchen counter s14..."` — mild template phrasing from Carbon, though grounded with concrete slot/object/frame).

---

## 5. All-Candidate Recall, Box IoU vs Independent GT & Rejection Breakdown

Reconstructing `v2_s1`'s exact candidate sequence (`seed=2026112802`, `1,282` mined candidates) pins the evaluated candidate prefix to indices `[0..841]`, containing **`531` unique target checks** (`528` completed visual checks in `v2_s1_summary.json`, `3` cancelled in-flight when row 500 landed; **`440` accepted boxes**, `0` missing from prefix).

### 5.1 All-Candidate Recall & Box IoU by GT Mask Area (`best_frame_px / (H*W)`)

| GT Mask Area Bucket | Eval Targets | Accepted (`Recall`) | Rejected (`Disagree`) | Recall (`GT IoU >= 0.50`) | Recall (`GT IoU >= 0.70`) | Accepted `GT IoU` (Mean / Med / **p10**) | All-Cand Mean `GT IoU` (`0` for miss) | Accepted `AC IoU` (Mean / p10) |
|---|---:|---:|---:|---:|---:|---|---:|---|
| **`<1%` (micro)** | `41` | `31` (`75.6%`) | `10` (`24.4%`) | `61.0%` | `41.5%` | `0.6892` / `0.7286` / **`0.4246`** *(FAIL `<0.70`)* | `0.5211` | `0.9535` / `0.9128` |
| **`1–5%`** | `192` | `153` (`79.7%`) | `39` (`20.3%`) | `71.4%` | `63.0%` | `0.7767` / `0.8388` / `0.5058` | `0.6189` | `0.9395` / `0.8899` |
| **`>=5%`** | `298` | `256` (`85.9%`) | `42` (`14.1%`) | `82.6%` | `77.9%` | `0.8651` / `0.9090` / `0.7259` | `0.7432` | `0.9614` / `0.9165` |
| **ALL (`N=531`)** | `531` | `440` (`82.9%`) | `91` (`17.1%`) | `76.8%` | `69.7%` | `0.8220` / `0.8811` / `0.6003` | `0.6811` | `0.9532` / `0.9031` |

*(Reference check by **GT 2D bbox area `(dy*dx)/1e6`**: `<1%` has only `n=3` evaluated targets because `pilot0_runner.py:214` enforces `best_frame_px >= 600` (`>=0.78%` of `240×320`), `3/3` accepted, `GT_IoU mean 0.8871 / med 0.8919 / p10 0.8774`; `1–5%` (`n=148`): `77.7%` accepted, `GT_IoU 0.7620 / 0.8152 / p10 0.5727`; `>=5%` (`n=380`): `84.7%` accepted, `GT_IoU 0.8428 / 0.8985 / p10 0.6203`.)*

### 5.2 All-Candidate Recall & Box IoU by Domain (All Sizes & `<1%` Micro Slice)

| Domain / Slice | Eval Targets | Accepted (`Recall`) | Rejected (`Disagree`) | Recall (`GT IoU >= 0.50`) | Recall (`GT IoU >= 0.70`) | Accepted `GT IoU` (Mean / Med / **p10**) | All-Cand Mean `GT IoU` | Accepted `AC IoU` (Mean / p10) |
|---|---:|---:|---:|---:|---:|---|---:|---|
| **`arkitscenes` (all)** | `84` | `74` (`88.1%`) | `10` (`11.9%`) | `84.5%` | `69.1%` | `0.8003` / `0.8472` / `0.5875` | `0.7051` | `0.9531` / `0.8800` |
| **`scannet` (all)** | `105` | `98` (`93.3%`) | `7` (`6.7%`) | `85.7%` | `79.1%` | `0.8425` / `0.9019` / `0.6402` | `0.7864` | `0.9547` / `0.9317` |
| **`scannetpp` (all)** | `342` | `268` (`78.4%`) | `74` (`21.6%`) | `72.2%` | `67.0%` | `0.8204` / `0.8788` / `0.6197` | `0.6429` | `0.9527` / `0.9042` |
| `arkitscenes` (`<1%` mask) | `0` | `0` | `0` | — | — | — | — | — |
| `scannet` (`<1%` mask) | `1` | `1` (`100%`) | `0` (`0%`) | `0.0%` | `0.0%` | `0.4754` / `0.4754` / `0.4754` | `0.4754` | `0.9718` / `0.9718` |
| `scannetpp` (`<1%` mask) | `40` | `30` (`75.0%`) | `10` (`25.0%`) | `62.5%` | `42.5%` | `0.6963` / `0.7387` / **`0.4222`** | `0.5222` | `0.9529` / `0.9110` |

### 5.3 Disagreement Rate & Full Rejection Breakdown (`v2_s1_summary.json`)
- **Unique Visual Target Checks**: `528` total → **`440` agreed (`83.33%`)**, **`88` disagreed/occluded (`16.67%` disagreement rate)**.
- **Trace Candidates Evaluated**: `829` total (`500` emitted + `329` rejected → **`60.31%` trace acceptance rate**):
  - `argon_carbon_disagreed_or_occluded`: **`209`** (`25.21%` of evaluated traces; amplified vs `16.67%` target rate because multi-operand traces fail if any operand disagrees)
  - `recompute_gate:robotic_boilerplate_in_think:standard processing applied`: **`114`** (`13.75%` of evaluated traces — actively caught and blocked by the deterministic gate)
  - `author_api_err:ReadTimeout`: **`4`** (`0.48%`)
  - `author_api_err:RuntimeError`: **`2`** (`0.24%`)

---

## 6. Visual Root-Cause Diagnosis & Downstream Recommendations

Visual inspection of the `16` lowest-`GT_IoU` boxes overall (`runs/v2_s1/audit_low_gt_iou_grid.png`) and the `16` lowest-`GT_IoU` `<1%` micro-positives (`runs/v2_s1/audit_micro_lt1pct_grid.png`) isolates why `Argon ∩ Carbon` agreement (`p10=0.9128`) diverges from raster `GT_IoU` (`p10=0.4246` on `<1%`):

1. **ScanNet++ 2D mesh-to-RGB raster projection shift (~8–20 px) on `<1%` objects**: On `16/16` worst `<1%` micro-positives (`toilet paper holder`, `fan`, `phone`, `spray bottle`, `computer tower`, `bottle`, `mug`), **Argon+Carbon boxed the exact visible object**, while ScanNet++'s projected 2D raster mask sits shifted 8–20 px off the object (or clips a ScanNet `trash can` to its top rim only). On a `25×30 px` micro-object, a 10 px GT projection shift drops IoU from `~0.90` to `0.00–0.45`.
2. **Unannotated duplicate instances (4 of 16 worst overall)**: `books` (`gt=0.00`), `lamp` (`gt=0.00`), `trash can` (`gt=0.00`), and `whiteboard` (`gt=0.03`) in ScanNet++ had a second unlabeled instance in the same frame; Argon+Carbon agreed (`AC_IoU >= 0.96`) on the unlabeled instance.
3. **Inverted-U `door frame` / `doorframe` geometry (4 of 16 worst overall, `gt=0.14–0.25`)**: Full frame bounding boxes enclose empty doorway interior while Argon+Carbon box one vertical jamb (or vice versa).
4. **Taxonomy / GT label mismatch**: `arkitscenes/42897668` `sink` (`gt=0.14`) labels the entire vanity cabinet as `sink`, whereas Argon+Carbon boxed the ceramic basin; `scannet/scene0540_02` `counter` (`gt=0.19`) mislabeled the stove as `counter`, while Argon+Carbon boxed the actual kitchen counter.

### Concrete Actions for Downstream Use & Next Factory Revision
1. **Traces (`v2_s1_traces.jsonl` + streaming `v2_s2_traces.jsonl`)**: Cleared for Stage-3 SPLIT/GeoAPI SFT (`100%` math/XML/split integrity, `100%` symbolic referent/answer accuracy on 200-row audit).
2. **OWNHEAD 2D Grounding (`v2_s1_boxes.jsonl` / `v2_s2_boxes.jsonl`)**:
   - **Mandatory per Astra 6.2**: Pass `consensus_box_1000` through offline **SAM 3** to extract eroded foreground masks (never rectangle fill), and pair with verified empty-frame negatives (`30%` empty / `40%` micro-positive / `30%` ordinary).
   - **Pre-training box filter**: Exclude `door frame`/`doorframe` structural surrounds and require `gt_iou >= 0.50` when exporting GT-paired supervision (retains `408/440 = 92.7%` of `v2_s1` boxes while eliminating all unannotated-duplicate swaps and jamb mismatches).
   - **Micro-object sampling**: Lower `pilot0_runner.py`'s `best_frame_px >= 600` floor to `>= 150 px` (`0.2%–1.0%` area) in a dedicated grounding shard so `arkitscenes` and `scannet` also supply `<1%` micro-positives.
   - **Verifier fix**: Replace `(objs[0].oof_max_joint_score or 1.0) >= 0.30` in `verify_v2.py:101` with `objs[0].oof_max_joint_score is None or objs[0].oof_max_joint_score >= 0.30`.
