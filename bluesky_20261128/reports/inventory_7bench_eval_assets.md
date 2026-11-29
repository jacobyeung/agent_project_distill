# Stage-3 eval asset inventory: `R0-dev`, `dev_twins`, and the 7 official benchmarks

2026-11-29, lane `spatial_v2_v11/build_stage3_eval`. Lookups used only exact paths, `ls` at depth 1–2, and `gcloud storage ls` on known prefixes. No benchmark asset is on GCS yet, so every row below needs staging before an Orchard run.

**Status key:**
- **verified:** opened or counted in this session.
- **unverified:** path from `result_dynamic_4d_prep.md`. The `trinity-0-13` SSH timed out at 60 s and was not retried.

## Normalized eval JSONL (built this session with `prepare` / `prepare-dev-twins`)

| Set | Raw source (exact path) | Items | Normalized JSONL | Status |
|---|---|---:|---|---|
| `dev_twins` (28 unseen rooms) | `trinity-2-28:/scratch/jjyeung/orch_home_distill/work_bs4_counterfactual_slots/cache/{dataset_rows.json,twin_pairs.json,split_manifest.json}` (`manifest_sha256 3b1ea309…`) | 1,081 (258 pairs: chiral_180 92, rel_size_swap 86, motion_yaw_reversal 80; 501 ordinary) | `trinity-2-28:/scratch/jjyeung/stage3_eval_assets/dev_twins.jsonl` (sha `5d3fca33…`) | verified |
| `vsi5130` | `/data2/jjyeung/agent_project_data/datasets/original_vsibench_full.json` (SHA `36de8de7…ca5c1e`) | 5,130 (2,490 MCQ / 2,640 numeric, 10 categories) | `trinity-2-18:/scratch/jjyeung/stage3_eval_assets/vsi5130.jsonl` | verified |
| `revsi999` | `/data2/jjyeung/agent_project_data/external_benchmarks/revsi/ground_truth_metadata/32_frame.parquet` (6,158 rows) ∩ `revsi/hf_metadata/tiny_set_question_ids.txt` | 999 (271 MCQ / 728 numeric, 13 categories) | `trinity-2-18:/scratch/jjyeung/stage3_eval_assets/revsi999.jsonl` | verified |
| `vsti450` | `/home/jjyeung/agent_project/agent/vstibench_repr_450_v3.json` (binding SHA `d7c16986…` per `SCORING_AND_BANKING.md`) | 450 (350 MCQ / 100 numeric, 9 categories) | `trinity-2-18:/scratch/jjyeung/stage3_eval_assets/vsti450.jsonl` | verified |

In all three benchmark files, every MCQ gold resolves to a letter and every numeric gold parses. Rebuild with `python -B spatial_v2/eval_7bench_qa.py prepare --benchmark <b> --raw <path> [--id-filter <ids>] --out <b>.jsonl`. These files sit on node-local `/scratch`, so the 7-day cleaner will drop them. They rebuild in seconds.

## Raw assets still to normalize

| Set | Exact path | Count | Status / note |
|---|---|---:|---|
| `R0-dev` QA (100) | **Not located.** R0 room list (372 rooms, R0-rl + R0-dev): `trinity-2-28:/scratch/jjyeung/orch_n30/nvkey1/work/excl/R0_ROOMS.txt`. Candidate eval dir: `trinity-0-13:/scratch/jjyeung/eval_Cp1_m200_r0dev_013/` | 100 | unverified; **gap** |
| `B0` baseline preds on R0-dev + dev_twins ordinary rows | **Not located** | – | **gap** (needed for the `+3 pp` and ordinary-drop gates) |
| `resti_clean` | `trinity-0-13:/scratch/jjyeung/newbench/questions/KEY_resti1782.json`; videos/QA also at `/data2/jjyeung/agent_project_data/external_benchmarks/sti_bench/{qa.parquet,videos_indoor_scannet,videos_outdoor_waymo,videos_desktop_omni6dpose}` | 1,782 raw | questions unverified; `sti_bench` dir verified. **Gap:** no lineage-clean exclusion manifest exists, and the evaluator refuses `resti_clean` without one |
| `dsi` | `trinity-0-8:/scratch/jjyeung/r3746_dsi_base_python/remote_0_8_check.json` (129,082 B, verified present; `membership_sha256 c66f64d4…`); GT/frames at `/data2/jjyeung/agent_project_data/dsi_mmsi_gt_subsets_20260924/dsi/{frames,acceptance.json,discovery.json}` | 1,000 (4 augs) | file present; the question/answer file inside is not yet identified |
| `egoexo4d_2ab` | `trinity-0-13:/scratch/jjyeung/ego_tracks/track2_full210/questions/QUESTIONS_PUBLIC.jsonl` | 210 Qs / 41 takes | unverified; `PUBLIC` likely has no answers, so the answer-key path is a **gap** |
| `hd_epic` | `trinity-2-28:/scratch/jjyeung/lv_pt_1122_t714/questions/hdepic_fl_152.jsonl` (5-way MCQ, `qid`/`sid`/`options`, no gold field); prereg `/scratch/jjyeung/lv_me_1122/data/PREREG_62_recordings.tsv` | 152 (the ledger also says 128) | verified present; **gap:** answer-key path, and 152 vs 128 needs a ruling (`expected_count=None`) |

## Media and geometry inputs

- **VSI/VSTI videos:** `/data2/jjyeung/agent_project_data/vsibench_videos` (512 scenes).
- **ReVSI frames:** `revsi/32_frame/`.
- **HD-EPIC stores:** `r3714/r3715_hdepic_keepset_20261128.tar.zst`.
- **`--run-geom-eval` defaults (Trinity paths):**
  - K1 manifest: `/scratch/jjyeung/orch_n30/k1_ops3/work/manifest_v2/a40fbc19.json`
  - K1 frames: `/scratch/jjyeung/k1_frames`
  - Hab90: `/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/habitat_rand100_smoke20_rgb_gtdepth_100frames.npz`
  - All three verified on `trinity-2-28`. On Orchard, pass `--manifest/--frames-root/--gt-root/--habitat-npz` through `--geom-extra-args`. K1 data is in `gs://…/spatial_v2/stage2_data_v1/k1_stage2_bundle.tar`.

## GCS staging needed before the Orchard 7-bench run

- `gs://cmu-gpucloud-jjyeung/spatial_v2/` holds only `dyn4d_inputs_v1/`, `dyn4d_teachers_v1/`, `s2_v11_smoke20/`, and `stage2_data_v1/`.
- No benchmark JSONL, media, R0-dev, or dev_twins assets are staged.
- **Stage to** `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/bench7/`:
  - `<benchmark>.jsonl`
  - `media_<benchmark>.tar[.zst]`
  - `lineage_exclusions.json`
  - code tar `spatial_v2_code_s3eval_v1.tar.zst`
- **Integration contract:** the evaluator calls `spatial_v2.stage3_data:build_zero_tool_eval_inputs(model_input, tokenizer=, model=, device=, media_root=)` by default. Override with `--input-builder`. The `build_stage3_core` lane must expose that name or tell us its name.
