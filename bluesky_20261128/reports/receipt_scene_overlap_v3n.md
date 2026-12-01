# Scene and venue overlap check for E05 v3n (lane `spatial_v2_v11/scene_overlap_v3n`, L9)

Run 2026-12-01 11:25–11:40Z on trinity-2-18. Specification: `reports/design_s3_redo_v2.md` §7. Read-and-compare only: no job, no data, no code change. From benchmark and R0-dev files only `scene_id`, `media.dataset`, `media.canonical_scene`, `media.take_uid` and `media.take_name` were read, and items were counted per scene.

## Result
- **Five reportable benchmarks: 0 H1, 0 H2, 0 H3.** No training capture in any stream I could enumerate shares an exact id or a physical room key with a scene in vsi5130, revsi999, vsti450, dsi or egoexo4d_2ab.
- **R0-dev: 0 H1, 0 H2.** All 98 rooms with items, and all 100 listed rooms, are in the guard's `R0_ROOMS.txt`.
- **dev_twins: the expected overlap, confirmed.** It is total, and it is the only overlap found: 149 H1 and 22 H2 pairs, all on the 30 dev_twins scenes (28 rooms).
- **Known case, ARKit venue 381879: no hit.** Videos 41159521 and 41159526 belong to ARKitScenes' own *Training fold*. Neither is in any Spatial-V2 training stream. Video 41159525 is in vsi5130 and revsi999, and the guard lists all four of the venue's videos.
- **Files.** `stage/scene_overlap/hits.json` has every hit plus the per-benchmark summary. `stage/scene_overlap/near_extra.json` has the nearest non-matching ids and the uuid cross-checks.

## Inputs (all hashes verified)
| Side | Object | Hash | Ids |
|---|---|---|---|
| E05 v3n (compared; the file to be trained on) | `gs://…/stage2_data_v1/e05_v3n_r2_all_verified.jsonl`, the newest at run time (11:29Z) | `fdeba519…656a` = sidecar | 7,991 rows on 231 captures |
| E05 v3n r2, launcher view | `e05_v3n_r2_s2_nodt.jsonl` | `42678fed…4792` = sidecar | 7,289 rows on 202 captures |
| E05 v3n r1 (also run) | `e05_v3n_all_verified.jsonl` | `f672ea79…800a` | 8,033 rows; same 231 captures as r2; same result (`hits_v3n_r1.json`) |
| E05 v2 (Stage-2 and v1.1 QA, already trained) | `gs://…/e05_v2_all_verified.jsonl` | `30e40631…ce96` = sidecar | 5,476 rows on 213 captures |
| K1 geometry (Stage-1A/1B/2/3 replay) | trinity-2-28 `a40fbc19.json` | `e684e0c7…6215` | 300 captures: 242 train, 58 held out (validation only); ARKit 162, ScanNet 51, ScanNet++ 87 |
| E05 factory source | trinity-2-28 `sb_kbox4/pinned_train.json` | — | 239 captures |
| Stage-1B masks and QMG | trinity-2-28 `stage1b_mask_targets/split_manifest.json` | — | 208 train + 25 train_dev captures |
| HabMultiFov | trinity-2-28 `work_hab_multifov_train/out/manifest.jsonl` | — | 120 clips on 61 MP3D scenes |
| Dyn4D | `gs://…/dyn4d_inputs_v1/clean_dyn4d_train_manifest{,_shard01}.jsonl` | — | 400 clips (200 Ego4D v1 train, 200 Argoverse2 sensor train); 400 = Stage-2's `dyn4d_len` |
| Benchmarks | `gs://…/stage3_eval_v1/manifests/{vsi5130,revsi999,vsti450,dsi,egoexo4d_2ab,dev_twins}.jsonl` | all six = their `.sha256` sidecars | per-scene id/count TSVs in `stage/scene_overlap/ids/` |
| R0-dev | `stage/r0dev_eval/out/r0_dev.jsonl`; `R0_DEV_ROOMS.txt` | `11b531c8…a843` | 98 rooms with items; 100 listed |
| Guard and aliases | trinity-2-28 `nvkey1/work/excl/` | directory digest `0285de23…` = `CANONICAL_K1_EXCL_DIR_SHA256`; `arkit_3dod_metadata.csv` `657020f2…` (equals the input pinned inside `benchmark_scene_exclusions.json`) | 5,047 videos, 5,039 with a visit; 511 physical groups |

The capture lists of all indoor-scan streams lie inside the 300 K1 captures, which cover 147 ARKit venues, 42 ScanNet rooms and 87 ScanNet++ scenes.

## Per benchmark
| Set | Distinct scenes | Items | Dataset mix | H1 | H2 | H3 (key missing from guard list) | Comparison mode |
|---|---:|---:|---|---:|---:|---:|---|
| vsi5130 | 288 | 5,130 | ARKit 150 (150 venues), ScanNet 88 (88 rooms), ScanNet++ 50 | 0 | 0 | 0 / 288 | room and venue level; ScanNet++ exact id only |
| revsi999 | 302 | 999 | ARKit 142 (142 venues), ScanNet 68, ScanNet++ 44, 3RScan 30, MultiScan 18 | 0 | 0 | 0 / 302 (3RScan and MultiScan found in the list's `other_corpora`) | same; 3RScan and MultiScan exact id only (no training stream uses them) |
| vsti450 | 311 scans (141 rooms) | 450 | ScanNet | 0 | 0 | 0 / 311 | room level |
| dsi | 919 clips | 1,000 | CameraBench 137, internet 469, K700 126, LLaVA-178k 136, SynFMC 51 | 0 | 0 | 0 / 919 (hash → relative path via `manifests/dsi_scene_to_relpath.json`, augmentation prefix stripped, found in `other_corpora`) | exact id only; no training stream draws from these sources |
| egoexo4d_2ab | 64 takes | 205 | Ego-Exo4D | 0 | 0 | not applicable: the list has no Ego-Exo4D section | exact uuid and take name against all Dyn4D video, scene and subject ids: 0 shared of 128 against 601 |
| dev_twins | 30 (28 rooms) | 1,081 | ARKit 15, ScanNet 6, ScanNet++ 9 | 149 | 22 | not applicable | expected overlap; see below |
| R0-dev | 98 (100 listed) | 2,169 | ScanNet++ | 0 | 0 | 0: 98/98 and 100/100 in `R0_ROOMS.txt` | exact id, plus numeric-equivalence (see aliases) |

No identifier matched across datasets either: 0 bare-id matches with a different dataset prefix.

**Nearest non-matching identifiers, as evidence that the comparison ran** (`near_extra.json`):
- ARKit: closest videos are benchmark 42898544 (venue 426152) and training 42898541 (venue 426168), 3 ids apart in different venues. vsi5130 shares 0 of its 150 venues with the 147 training venues; revsi999 shares 0 of 142.
- ScanNet: closest rooms are benchmark scene0149 and training scene0150. Training rooms span 0150–0694, and the 0000–0149 block is the guard's ReSTI trap.
- ScanNet++: the longest shared prefix is 3 characters (benchmark `acd95847c5`, training `acd69a1746`). For R0-dev it is also 3 (`712b9ae775` vs `712dc47104`).

## dev_twins: the expected overlap
- **Training streams.** All 30 dev_twins scenes are K1 training captures, so geometry trained on them. They are also in the E05 v2 rows (835 rows, Stage-2 QA), the pinned factory list and the Stage-1B/QMG split.
- **E05 v3n r2.** The file holds 702 rows on 29 of the 30 scenes; `arkitscenes/42898745` has none.
- **Shared rooms.** Two pairs of dev_twins scenes share a room: `scene0676_00`/`_01` and ARKit 42898740/42898745 (venue 426154). The K1 sibling `arkitscenes/47331878` (venue 470886, with dev_twins 47331880) is a K1 geometry capture and has no E05 v3n rows.
- **After launcher exclusion.** Removing every row on the dev_twins rooms leaves 7,289 rows on 202 captures. That equals `e05_v3n_r2_s2_nodt.jsonl` exactly. **For r2 the expected Stage-3 row count is 7,289, not r1's 7,324.**
- **Status.** dev_twins is not held out under any reading. It may appear only as the design's disclosed training-fit line.

## Alias rules
| Dataset | Rule used on both sides | Status |
|---|---|---|
| ScanNet | `sceneNNNN_MM` → `scannet/sceneNNNN` (as `canonical_room_keys`) | **Verified** for training: 51/51 K1 `room` fields agree. Benchmarks use the same scan-id convention |
| ARKitScenes | video → `arkitscenes/venue<visit_id>` from `arkit_3dod_metadata.csv`; a video with visit NA keeps its own key | **Verified.** 162/162 K1 `room` fields equal the metadata venue, and 444/444 E05 `canonical_room` fields agree. Every benchmark ARKit video is in the metadata with a visit: 150/150 and 142/142, 0 NA, 0 missing |
| ScanNet++ | `scannetpp/<id>`, no grouping | **Exact identifier only.** No source on disk groups several ScanNet++ scans of one site, so rescans of the same site under different hashes cannot be detected |
| ScanNet++ id corruption | Three R0-dev ids (`511061232`, `7104910700000`, `736536044`) and one R0-rl id in `R0_ROOMS.txt` (`717485935`) are not 10-hex ScanNet++ ids. They look number-parsed: a leading zero dropped, and `71049107e5` read as a float | Checked by numeric equivalence: no training ScanNet++ id parses to the same number, and every training ScanNet++ id is 10-hex. The guard would miss a future training row that carries the true hex form |
| 3RScan, MultiScan, MP3D, DSI, Ego-Exo4D, Ego4D, Argoverse2 | own namespaces | exact identifier only; no indoor-scan training stream shares a namespace with them |

**Reviewer's alias gap.** `canonical_room_keys` collapses rescans only for ScanNet; that part is true. For ARKit the code path is closed in practice:
- The guard receives each capture's `room` field, which is already the venue key.
- `benchmark_scene_exclusions.json` lists venue groups and every video of each venue.

Every benchmark physical key is in that list (0 H3), so the guard as configured would have refused any H2 training capture. The completeness assumption now holds by direct check for the five benchmarks, with these limits:
- It holds for Ego-Exo4D only through Dyn4D's separate guard plus my uuid check.
- It holds for ScanNet++ only at the exact-id level.

## Streams not checked, or checked only by assumption
- **Not checkable from identifiers.** The external pretraining data of the Qwen3.5-9B base and of the DA3 base weights under `arm_c`. These may include ScanNet, ScanNet++ or ARKitScenes scenes. No claim is made for them.
- **Stage-1A `arm_c_v5_ckpt_best.pt`.** `train_arm_c.py` reads `LocalK1CaptureDataset`, i.e. the same K1 manifest and guard. It is checked through K1, but the link from checkpoint to run is assumed.
- **QMG `qmg_ab640_best_ckpt.pt`.** Its trainer (`work_qwen_micro_grounder/train_eval.py`) reads only `stage1b_mask_targets/manifest_train{,_dev}.jsonl`. It is checked through the Stage-1B split, but the link from checkpoint to run `ab_640_*` is assumed by name.
- **`k1_stage2_bundle.tar` on Orchard.** Its own `exclusions/` directory was not opened. The guard's digest check at start-up covers it.

## What can be claimed as held-out
- **vsi5130, revsi999, vsti450.** No scene, ScanNet room or ARKit venue of these benchmarks appears in any Spatial-V2 training stream:
  - E05 v3n r2;
  - E05 v2;
  - K1 geometry, train and held-out;
  - the factory pinned list;
  - Stage-1B/QMG masks.

  Every benchmark room is in the guard's list. They may be reported as held out at the room level for all Spatial-V2 training, with two limits:
  - ScanNet++ scenes are checked by exact id only, since no site grouping exists.
  - Nothing can be said about the external pretraining of the Qwen3.5 base or the DA3 base.
- **dsi and egoexo4d_2ab.** Their sources (CameraBench, internet, K700, LLaVA-178k and SynFMC clips; Ego-Exo4D takes) share no identifier with any training stream. The closest stream is Dyn4D, which holds Ego4D v1 and Argoverse2 clips. They are held out by identifier. Physical-place overlap between Ego4D and Ego-Exo4D recordings cannot be established from ids.
- **R0-dev.** It may serve as the held-out gate. Its 98 ScanNet++ rooms appear in no training stream and in no benchmark, and all are guarded, with two limits:
  - ScanNet++ is compared by exact id only.
  - Three of its ids are number-mangled; numeric equivalence was checked and found no match.
- **dev_twins.** It cannot be reported as held out:
  - Every scene was trained on, in K1 geometry and in E05 v2 QA.
  - 702 rows of the E05 v3n r2 file sit on its scenes. The launcher removes them, leaving 7,289 rows.
- **Pending decisions.** Nothing found here changes what the design already allows to be reported. No E05 v3n row needs to be dropped, and no R0-dev item leaves the gate.

## Housekeeping
The six benchmark manifests were streamed once into `/dev/shm/jj_l9_*.jsonl` (mode 600, 4.7 MB) for id extraction. These copies hold question fields. Their removal is queued in `agent/PENDING_USER_COMMANDS.md`. Nothing derived from question, option or answer fields was written anywhere.

Scripts: `stage/scene_overlap/{extract_ids.py, rows_ids.py, compare.py, near_extra.py}`.

Reproduce:
```
/scratch/jjyeung/envs/gemini_proxy_v1/bin/python3 -I -B compare.py train/e05_v3n_r2_ids.jsonl train/e05_v2_ids.jsonl fdeba519…
```
