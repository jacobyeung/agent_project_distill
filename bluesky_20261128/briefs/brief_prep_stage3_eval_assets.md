# Lane: `spatial_v2_v11/prep_stage3_eval_assets` — Resolve Missing G3 / 7-Benchmark Answer Keys & Stage Lightweight G3/Manifests to GCS

## Context
Read `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/inventory_7bench_eval_assets.md` first.
We already have verified normalized JSONLs for `dev_twins` (1,081 items), `vsi5130` (5,130), `revsi999` (999), and `vsti450` (450). Stage-2 (`JOB_ID=177075`) is training on Orchard right now (~3.5 hr left). We need to resolve the remaining manifest/answer-key gaps AND measure exact media sizes BEFORE Stage-3 finishes!

## Exact Tasks (STRICTLY ZERO broad NFS scans — exact paths & depth 1–2 only!)
1. **Resolve the 5 manifest/answer-key gaps from `inventory_7bench_eval_assets.md`:**
   - Read exact known docs/scripts (NO `find`/`du`/`grep -r` over `/home` or `/data*`!):
     - `/home/jjyeung/agent_project/agent/docs/SCORING_AND_BANKING.md` (if exists) or `ls /home/jjyeung/agent_project/agent/docs/`
     - `ls /home/jjyeung/agent_project/agent/evaluation/`
     - `ls /data2/jjyeung/agent_project_data/distillation_orchestrator_20260918/` (depth 1) and `SPATIAL_V2_FINDINGS_AND_WINNERS.md` (`grep -n "R0-dev\|resti\|hd_epic\|hdepic\|egoexo\|ego_tracks\|dsi"` on that single local file!)
     - Inspect `/data2/jjyeung/agent_project_data/dsi_mmsi_gt_subsets_20260924/dsi/` (depth 1) and `trinity-0-8:/scratch/jjyeung/r3746_dsi_base_python/remote_0_8_check.json` (single SSH if needed; stop without retry if SSH times out!).
     - Inspect `trinity-2-28:/scratch/jjyeung/orch_n30/nvkey1/work/excl/` (depth 1) and `trinity-2-28:/scratch/jjyeung/lv_pt_1122_t714/` (depth 2, local NVMe on `2-28`!) for `R0-dev` and `hd_epic` answer keys (128 vs 152).
     - Inspect `trinity-2-18:/scratch/jjyeung/` (local NVMe!) for any already-staged `resti`/`dsi`/`egoexo`/`hd_epic`/`r0dev` question/answer files!
   - Normalize every newly resolved benchmark with `python3 -B /scratch/jjyeung/orch_home_distill/spatial_v2/eval_7bench_qa.py prepare ...` (or inspect exact JSONL schema expected by `eval_7bench_qa.py`) and verify exact item counts & answer-key integrity.
2. **Stage Lightweight G3 + Eval Manifests (`< 3 GB` total) to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/` at `<= 7.0 MB/s`:**
   - Upload all verified normalized JSONLs (`dev_twins.jsonl`, `vsi5130.jsonl`, `revsi999.jsonl`, `vsti450.jsonl`, plus any newly resolved `r0_dev.jsonl`, `resti_clean.jsonl`, `dsi.jsonl`, `egoexo4d_2ab.jsonl`, `hd_epic.jsonl`, `lineage_exclusions.json`) with `.sha256` to `gs://cmu-gpucloud-jjyeung/spatial_v2/stage3_eval_v1/manifests/`.
   - Upload `trinity-2-28:/scratch/jjyeung/orch_home_distill/work_nav_e2e_vla`? NO — upload `trinity-2-28:/scratch/jjyeung/orch_home_distill/work_nav_e0_probe/out/habitat_rand100_smoke20_rgb_gtdepth_100frames.npz` (check size first; upload if `< 500 MB`!) + `dev_twins` frames/media if `< 2 GB` so `G3` gate eval (`dev_twins` + `Hab90` + `K1-heldout`) is 100% ready on Orchard GCS!
   - **NEVER transfer > 10 GB total** in this lane! For large 7-benchmark video/frame media (`vsibench_videos`, `revsi/32_frame`, `sti_bench`, `dsi/frames`, `egoexo4d`, `hd_epic`), ONLY report their exact sizes (using `ls -lh` or known manifest counts — NEVER `du -sh` over NFS `/data*`!) and whether any already exist on Orchard `/project` or GCS (`gs://cmu-gpucloud-jjyeung/...`)!
3. **Deliverable:**
   - Update `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/inventory_7bench_eval_assets.md` (or write `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/receipt_stage3_eval_assets_v1.md`) with exact resolved paths, GCS URIs uploaded, remaining gaps (if any), and total media staging size estimate for the 7 benchmarks. Report back in <= 15 lines.

## Hard Constraints
- NEVER run `find`, `du`, `ls -R`, `grep -r`, or bare `rg` over `/home` or `/data*`.
- NEVER transfer > 10 GB total; outbound internet strictly `<= 7.0 MB/s` (via `stream_throttled.py`).
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER edit any `.py` or `.sh` files in `spatial_v2/`.
- NEVER use `/home/jjyeung/google-cloud-sdk/bin/gcloud` (always `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`).
