# Lane: `spatial_v2_v11/close_eval_and_vla_gaps` — Verify DSI Media, Reconcile LIBERO `B0`/`B1` Paired Rows, and Locate Remaining 3/7 Eval Benchmark Assets

## Goal (Strictly Read-Only Research + 1 Report File)
Produce ONE verified report at `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/report_eval_and_vla_gaps_20261129.md` closing three concrete gaps needed before Stage-3 & Stage-4 readouts.

## Exact Tasks
1. **Verify `dsi_bench_videos.tar` coverage against `spatial_v2/manifests/dsi_scene_to_relpath.json`:**
   - Read `/scratch/jjyeung/orch_home_distill/spatial_v2/manifests/dsi_scene_to_relpath.json` and `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_stage_dsi_videos.md` (if present, else inspect `ls -la /scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/`).
   - Check whether every `relpath` in `dsi_scene_to_relpath.json` exists inside the staged `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/media/dsi_bench_videos.tar` (or check the exact source dir on `trinity-2-28.ib` or `/data2/jjyeung/agent_project_data/external_benchmarks/dsi_bench` / `DSI-Bench` — do NOT download the 2.84 GB tar!). Report exact matched count vs `919` unique scenes / `1,000` questions.
2. **Reconcile exact `B0` vs `B1` (`m544`) LIBERO-Spatial (`500` eps) + LIBERO-Plus `+Cam` (`376` eps) = `876` paired rows:**
   - Read `/data2/jjyeung/agent_project_data/distill_design/SPATIAL_V2_FINDINGS_AND_WINNERS.md` and `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/audit_spatial_v2_v11_codex.md` (only relevant lines via `rg -n "876|85.5|71.46|13.2|14.04|83.24|53.46"`).
   - Locate the exact source JSON / CSV / log files for `B0` and `B1` (`m544`) LIBERO-Spatial (`d5_s0`, 500 eps) and LIBERO-Plus `+Cam` (376 eps) on `trinity-2-18` or `trinity-2-28.ib` (exact paths referenced by those docs, NO broad NFS scans!).
   - Compute exact `k / N` for `B0` and `B1` on (a) `LIBERO-Spatial` (500), (b) `LIBERO-Plus +Cam` (376), (c) pooled (876), and (d) unweighted macro average of the two suites — and explain why `-13.2 pp` vs `-14.04 pp` differed!
3. **Locate remaining 3/7 Spatial QA eval assets + `R0-dev` WITHOUT touching `trinity-0-13` and WITHOUT broad NFS scans:**
   - Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/inventory_7bench_eval_assets.md`.
   - Use ONLY exact paths, `ls -la` (`-maxdepth 1..2` on named directories), or targeted `rg -n` on specific index files (like `/home/jjyeung/agent_project/agent/agentic_information_5.0/SCORE_INDEX.md` or `/data3/jjyeung/orch_n13_20261026/orch_home_52_1127/`) to check for copies OFF `trinity-0-13` of:
     a. **`R0-dev` (100 questions)** JSON/JSONL and any `B0` baseline predictions on `R0-dev` / `dev_twins`. (Check `trinity-2-28.ib:/scratch/jjyeung/orch_n30/nvkey1/work/` and `trinity-2-28.ib:/scratch/jjyeung/orch_home_distill/` at depth 1-2.)
     b. **`resti_clean` (ReSTI 1,782 / 600):** Check `/data2/jjyeung/agent_project_data/external_benchmarks/sti_bench/` (depth 1-2), `/data3/jjyeung/orch_n13_20261026/`, and `/home/jjyeung/agent_project/agent/` exact files for `KEY_resti1782`, ReSTI question text, and how to build the lineage-clean exclusion list (which scenes overlap K1 / E05 / ScanNet / ScanNet++ / ARKitScenes / Waymo / Omni6DPose?).
     c. **`egoexo4d_2ab` (210 Qs / held-out takes):** Check `/data3/jjyeung/orch_n13_20261026/orch_home_52_1127/REGISTRATION_T2V2_HELDOUT.md` and named sibling dirs (depth 1-2) and `/data2/jjyeung/agent_project_data/external_benchmarks/` (depth 1) for Ego-Exo4D questions, answer key, and media.
     d. **`hd_epic` (152 vs 128):** Check `trinity-2-28.ib:/scratch/jjyeung/lv_pt_1122_t714/` and `trinity-2-28.ib:/scratch/jjyeung/lv_me_1122/` (depth 1-2) and `/data3/jjyeung/orch_n13_20261026/orch_home_52_1127/` for the HD-EPIC answer key, the `128` vs `152` subset definition, and exact path to `r3714`/`r3715_hdepic_keepset_20261128.tar.zst`.

## Hard Constraints
- **DO NOT SSH to `trinity-0-13`** (timed out twice earlier; cluster stop rule).
- **NO broad NFS scans:** NEVER run `find`, `du`, `ls -R`, `grep -r`, or bare `rg` over `/home` or `/data*`. Use ONLY exact paths, `ls` at `-maxdepth 1..2` on a single named subdir, or `rg` on a single named file.
- **ZERO edits to any `.py` or `.sh` code files** (only write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/report_eval_and_vla_gaps_20261129.md`).
- **ZERO file deletions (`rm`, `rmdir`, `unlink`, etc.), ZERO Git commands, ZERO Orchard/Slurm job submissions.**
- **NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud`** (use `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh` if querying GCS).
- Report back in `<= 15` lines with exact verified paths and counts.
