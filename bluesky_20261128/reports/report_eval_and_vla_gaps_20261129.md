# Report: DSI media, LIBERO B0/B1 reconciliation, remaining eval assets (2026-11-29)

Lane `spatial_v2_v11/close_eval_and_vla_gaps`. Read-only. No `trinity-0-13` access, no deletes, no git, no uploads. One `gcloud storage ls/cat/cp` of small files; two batched `ssh trinity-2-28.ib` (ls/wc only).

## 1. DSI media

| Check | Result |
|---|---|
| Manifest `spatial_v2/manifests/dsi_scene_to_relpath.json` | `_meta.n = 922`; 922 scene ids, 922 unique relpaths |
| `stage3_eval_assets/dsi.jsonl` (trinity-2-18) | 1,000 rows, **919 unique `scene_id`**; all 919 are in the manifest; 3 manifest scenes have no question |
| Source dir `/data2/jjyeung/agent_project_data/req161_xbench_datasets_20260824/DSI-Bench/videos/<relpath>` | **922/922 manifest relpaths exist** (684,243,426 B), so 919/919 question scenes exist |
| GCS tar `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/media/dsi_bench_videos.tar` | present, 2,843,023,360 B, sha256 `12f5d3c2…cb23fce` (sidecar; upload log `bluesky_20261128/logs/dsi_upload.log` "done … 474s") |

- **Tar membership is not verified.** A tar has no index; listing members needs the full 2.84 GB read, which the brief forbids.
- The tar size matches the whole `DSI-Bench/videos/` tree (2,837,787,458 B on disk, plus about 5.2 MB tar headers), not just the 922 clips (684 MB). It is a superset of the manifest if it was built from the full tree. This is inferred from size only.
- Cheap proof, if wanted: stream the tar header-by-header on an Orchard node, or run the first eval preflight (`resolve_eval_media` fails closed on a missing file).

## 2. LIBERO B0 vs B1 (m544)

Source of the printed counts: the orchestrator prompt (`bluesky_20261128/briefs/brief_codex_audit_spatial_v2_v11.md`, `logs/astra62_nv_audit/prompt.md`, `SPATIAL_V2_FINDINGS_AND_WINNERS.md` line 16). B0 = job 176727, B1 = job 176717.

| Arm | Spatial k/N | +Cam k/N | Pooled k/N | Macro of the two suites |
|---|---|---|---|---|
| B0 | 436/500 = 87.20% | 313/376 = 83.24% | 749/876 = **85.50%** | 85.22% |
| B1 | 425/500 = 85.00% | 201/376 = 53.46% | 626/876 = **71.46%** | 69.23% |
| Δ B1−B0 | −2.20 pp | −29.79 pp | **−14.04 pp** (−123 rows) | −15.99 pp |

- **The printed "85.0% / 71.8% / −13.2 pp" matches none of the three recomputed weightings.** The brief's `85.0` and `71.8` are 749/876 → 85.5 and 626/876 → 71.5 only if rounded loosely; the stated delta (−13.2) cannot come from the supplied k/N. A pooled count gives −14.04 and a macro average gives −15.99.
- **Likely cause (unverified):** `compare_arms.py` is described as a "task-stratified bootstrap and exact McNemar". A task-stratified estimand weights each LIBERO task equally, not each episode, so its point estimate differs from 749/876 vs 626/876. The CI `[−15.18, −11.30]` is centred near −13.2, consistent with a stratified or bootstrap mean. I cannot confirm this without the compare output.
- **The per-episode paired rows are not on any storage I can reach:**
  - `gs://cmu-gpucloud-jjyeung/vla_libero/B{0,1}_spd5_s0_s17_k10_j1767{27,17}/` holds only `summary.jsonl` (checkpoint log), `trace.jsonl` (training loss, 3.4 MB; copied to `bluesky_20261128/zp_work/libero_cmp/`), configs and the 19.2 GB `pytorch_model.pt`. No eval or compare file.
  - The sealed kit (`/project/community/jjyeung/45e92888780e/kit`, which has `compare_arms.py`, `eval_plan.sh`) is Orchard-only. Eval ran in-job (`EVAL_IN_JOB=1`) and wrote to Orchard `/tmp/vll_*`.
  - **Next step:** read `compare_arms` output from the Orchard login node (`.orch_ssh.sh`) for jobs 176717/176727. That is the only way to get discordant counts and McNemar.
- **Citation rule:** cite the per-suite counts (436/500, 313/376, 425/500, 201/376). Cite the pooled delta as **−14.04 pp** (749/876 vs 626/876) unless the estimand is stated as task-stratified.

## 3. Remaining Stage-3 eval assets (nothing read from trinity-0-13)

| Asset | Finding | Status |
|---|---|---|
| **R0-dev (100 Qs)** | Not found. `ls` on 2-28 `/scratch/jjyeung/orch_n30/nvkey1/work/` found only `excl/`, no R0-dev QA or eval dir. `eval_Cp1_m200_r0dev_013` is on 0-13 only. Room list: `trinity-2-28:/scratch/jjyeung/orch_n30/nvkey1/work/excl/R0_ROOMS.txt` (372 rooms, `wc -l` 372; also at `stage2_gcs_pack/k1_tree/exclusions` symlink) | **gap** |
| **B0 baseline preds on R0-dev / dev_twins** | Not found anywhere reachable | **gap** |
| **resti_clean** | Question + gold key (1,782): `trinity-2-18:/scratch/jjyeung/stage3_eval_assets/raw_2_23/KEY_resti1782.json` (829,401 B). Also `raw_built/resti_raw.json` (75,770 B), `/data2/jjyeung/agent_project_data/external_benchmarks/sti_bench/qa.parquet` (377,484 B) and `videos_{indoor_scannet,outdoor_waymo,desktop_omni6dpose}`. The earlier receipt's "sti_bench is on Mind" is wrong: it is on Trinity `/data2`. Exclusion inputs on 2-28 `excl/`: `benchmark_scene_exclusions.json` (427,569 B), `dev_scene_exclusions.json`, `K1_SPLIT.json`, `WITHHELD_ROOMS_80.json`, `R0_ROOMS.txt`. **No lineage-clean manifest exists; I did not compute which ReSTI scenes overlap K1/E05/ScanNet/ScanNet++/ARKit/Waymo/Omni6DPose.** | questions + key: located; exclusion list: **gap** |
| **egoexo4d_2ab** | The "210 Qs / 41 takes" bank is the *development* bank (`trinity-0-13:/scratch/jjyeung/ego_tracks/track2_full210/…`, unreachable). The **held-out bank is 205 Qs / 64 takes** (2A 108, 2B 97), not 210 (`REGISTRATION_T2V2_HELDOUT.md`). Questions `QUESTIONS_PUBLIC_V2.jsonl` and `KEYS_PRIVATE.jsonl` are on `trinity-1-3:/scratch/jjyeung/ego_tracks/track2_v2_clean/` (held-out root; `/dev/shm/jjyeung_t2_v2_clean/protocol/` is volatile). Held-out frames: 6,119 files. 5 questions fail SPLIT reconstruction (H4), so use 205 or 200. Media is about 26 GB (1,215 files) on 1-3. Per-question outcomes: `orch_home_52_1127/SCORES_heldout_flash_205.json`, `HELDOUT_TAKELIST.json` | located on **1-3, not verified by me** (no ssh to 1-3) |
| **hd_epic** | **152 is the registered count** (`CERTIFIED_HDEPIC_OPEN.md`: 152/152 prefix, 12 scenes, 5-way MCQ, `QIDS_r3714_prefix152.txt`; Flash rows also n=152). **"128" appears in none of these docs.** I could not find its definition. Questions: `trinity-2-28:/scratch/jjyeung/lv_pt_1122_t714/questions/hdepic_fl_152.jsonl` (152 lines, no gold; list `FL152_sorted.txt` 152 lines; `FL152_rem131.txt` is 131 lines). Gold key: `trinity-2-28:/scratch/jjyeung/lv_me_1122/keys/KEYS_p9_fl.jsonl` (348 rows with `qid`, `correct_idx`, `choices`; a superset, I did not check that all 152 qids are present). Scorer key named by certs: `/scratch/jjyeung/lv_pt_1122/scorer/hxrep/P7/scorer_inputs/3d_perception_fixture_location.json` (not on 2-28; probably 3-30). Archives: `trinity-2-28:/scratch/jjyeung/r3714_hdepic_keepset_20261128.tar.zst` (19,944,696 B) and `r3715_hdepic_keepset_20261128.tar.zst` (9,205,579 B), each with a `.sha256` | 152: **located**; 128: **unresolved, ruling needed** (recommend 152) |

## Open items (ordered)
1. Pull `compare_arms` output for jobs 176717/176727 from Orchard to settle −13.2 vs −14.04 and get McNemar and discordant counts.
2. Rule on HD-EPIC: use 152 (all docs). Join `hdepic_fl_152.jsonl` to `KEYS_p9_fl.jsonl` by `qid`.
3. Build the ReSTI lineage exclusion list from the 2-28 `excl/` files. Needs a scene-key map for ReSTI.
4. Find or regenerate R0-dev and B0 predictions (only 0-13 holds them, and ssh to 0-13 is barred).
5. Verify the DSI tar membership on Orchard, or accept the first-preflight check.
6. dev_twins: the media audit (`receipt_stage3_media_audit.md`) found all 30 captures are K1 `train` rooms, so they are not unseen for Stage-2.
